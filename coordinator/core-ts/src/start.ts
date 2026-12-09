import { Effect } from "effect"
import { asNonEmptyString, isRecord, splitLines, type UnknownRecord } from "./gate"
import { KNOWN_EVENTS } from "./journal_views"

export const DEFAULT_LEASE = 720.0
export const SIDE_EFFECT_WINDOW = 600.0
export const DEFAULT_PARK_AFTER = 3
export const MAX_LOOSE_REQUEUES = 3
export const MAX_ATTEMPTS_WITHOUT_PR = 3
export const HOLD_LABEL = "stage:hold"
export const PARK_LABEL = "stage:parked"

export const DEFAULT_TEMPLATE: ReadonlyArray<string> = [
  "Goal and why",
  "Context",
  "Scope and non-goals",
  "Design fit",
  "Blocked by",
  "Acceptance and proof",
  "Empirical proof",
  "CI",
  "Must not cause",
  "Data/secrets and stop conditions",
  "Failure behavior",
  "Rollback",
  "Gate",
  "Finish"
]

export const DEFAULT_OPEN_ONLY: ReadonlySet<string> = new Set([
  "Failure behavior",
  "Empirical proof",
  "Standing instruction"
])

export const VALID_STAGES: ReadonlySet<string> = new Set(["backlog", "todo"])
export const VALID_PRIORITIES: ReadonlySet<string> = new Set(["1", "2", "3", "4"])
export const VALID_TYPES: ReadonlySet<string> = new Set([
  "standard",
  "risky",
  "design",
  "large",
  "ui",
  "research",
  "rca",
  "chore"
])

export const LEGACY_BUILDERS: Readonly<Record<string, string>> = {
  deepseek: "neon",
  kimi: "neon",
  router: "neon"
}

export const DEFAULT_REPOS: Readonly<Record<string, UnknownRecord>> = (() => {
  const out: Record<string, UnknownRecord> = {
    "shyamsivakumar/mac-ops": {
      key: "MO",
      hotFiles: ["coordinator/v2/tick.py", "coordinator/tools/ticket"]
    },
    "digitized/Concerning": { key: "NING" }
  }
  for (const [r, k] of [
    ["strategy-replay-workbench", "SRW"],
    ["scrapers", "SCR"],
    ["sams-llm-wiki", "LMW"],
    ["fantasy-football-toolkit", "FFBT"]
  ] as const) {
    out[`shyamsivakumar/${r}`] = { key: k }
  }
  for (const [r, k] of [
    ["scripture-scroll", "STS"],
    ["CineJar", "JAR"],
    ["openscan", "OPN"],
    ["recoup", "RCP"],
    ["catalouge", "CTL"],
    ["tunerise", "TNR"]
  ] as const) {
    out[`shyamsivakumar/${r}`] = { key: k, maxBuilders: 0 }
  }
  return out
})()

const HEADING_RE = /^(#{1,6})\s+(.*?)\s*#*\s*$/
const TITLE_KEY_RE = /^([A-Za-z][A-Za-z0-9]*)-([0-9]+)\b/
const LABEL_LINE_RE = /^\s*(?:\*\*)?\s*([0-9A-Za-z][^:]*?)\s*(?:\*\*)?\s*:\s*(?:\*\*)?(.*)$/
const FENCED_RE = /```.*?```/gs
const DETAILS_RE = /<details\b.*?<\/details>/gis
const COMMENT_RE = /<!--.*?-->/gs
const REPO_REF_RE = /\b([A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+)#([0-9]+)\b/g
const BARE_REF_RE = /(?<![\w/#])#([0-9]+)\b/g
const RESTART_RE =
  /\b(restart|redo|again|reopen|rework|retry|fix|start over|another pass|not done|incomplete)\b/i
const CLOSE_PASS_RE = /VERDICT: PASS\.\s*Merged via #([0-9]+)\b/g
const PARTIAL_YES_RE = /^[ \t]*Partial:[ \t]*yes\b/im
const SHA_RE = /^[0-9a-f]{40}$/
const BRANCH_RE = /^[A-Za-z0-9_][A-Za-z0-9._/-]*$/
const REQ_TICKET_RE = /^ticket:([^/\s#]+\/[^/\s#]+)#([0-9]+):a([0-9]+)$/
const ISSUE_URL_RE = /^https?:\/\/[^/]+\/([^/\s#]+\/[^/\s#]+)\/issues\/[0-9]+/
const ISO_Z_RE = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})(?:\.(\d{1,6}))?Z$/

const PARKABLE: ReadonlySet<string> = new Set([
  "type_label",
  "stage_label",
  "label",
  "key",
  "template",
  "scope_missing",
  "already_merged",
  "approval_required",
  "attempts_cap",
  "repo_unconfigured"
])

const CRITICAL_STATE_EVS: ReadonlySet<string> = new Set([
  "claim",
  "claim_released",
  "ticket_started",
  "attempt_started",
  "launched"
])

const PROSE_SLASH_WORDS: ReadonlySet<string> = new Set([
  "and/or",
  "or/and",
  "yes/no",
  "true/false",
  "pass/fail",
  "read/write",
  "input/output",
  "on/off",
  "in/out"
])
const SCOPE_EXT_RE = /[^/\\]\.[A-Za-z][A-Za-z0-9]{0,9}$/
const SCOPE_BAD_CHARS_RE = /[\s()\[\]{}'\"?!;<>]/
const SCOPE_BARE_SPLIT_RE = /\s*(?::\s+|—\s+|-\s+)/

export interface StartCandidate {
  readonly repo: string
  readonly ticket: number
  readonly key: string | null
  readonly attempt: number
  readonly priority: number | null
  readonly ticket_type: string | null
  readonly scope: ReadonlyArray<string>
  readonly stacked_on: string | null
  readonly stack_ref: string | null
}

export interface Refusal {
  readonly repo: string
  readonly ticket: number
  readonly reason: string
  readonly category: string
  readonly log: boolean
  readonly consecutive: number
  readonly park: boolean
}

export interface ParkAction {
  readonly repo: string
  readonly ticket: number
  readonly reason: string
  readonly label: string
  readonly comment: string
  readonly consecutive: number
}

export interface Ready {
  readonly start: ReadonlyArray<StartCandidate>
  readonly refused: ReadonlyArray<Refusal>
  readonly parked: ReadonlyArray<ParkAction>
  readonly events: ReadonlyArray<UnknownRecord>
  readonly unknown: ReadonlyArray<UnknownRecord>
}

const isSeq = (v: unknown): v is Iterable<unknown> =>
  typeof v === "object" &&
  v !== null &&
  Symbol.iterator in v &&
  !(v instanceof Uint8Array) &&
  !isRecord(v)

const asInt = (v: unknown, lo = 1): number | null =>
  typeof v === "number" && Number.isInteger(v) && v >= lo ? v : null

const asciiPosInt = (s: string): number | null => {
  if (!/^[0-9]+$/.test(s)) return null
  const n = Number.parseInt(s, 10)
  return n > 0 ? n : null
}

const ticketInt = (v: unknown): number | null =>
  typeof v === "number" ? asInt(v) : typeof v === "string" ? asciiPosInt(v) : null

const asNum = (v: unknown): number | null =>
  typeof v === "number" && Number.isFinite(v) ? v : null

const canon = (text: string): string =>
  text
    .toLowerCase()
    .split(/[\s/,]+/)
    .filter((w) => w.length > 0 && w !== "and")
    .join(" ")

const iterVals = (raw: unknown): Array<unknown> | null => {
  if (isRecord(raw)) return Object.values(raw)
  if (raw instanceof Map) return Array.from(raw.values())
  if (Array.isArray(raw) || isSeq(raw)) return Array.from(raw as Iterable<unknown>)
  return null
}

const partition1 = (s: string, sep: string): readonly [string, string, string] => {
  const idx = s.indexOf(sep)
  return idx === -1 ? [s, "", ""] : [s.slice(0, idx), sep, s.slice(idx + sep.length)]
}

const lastPart = (s: string, sep: string): string => {
  const idx = s.lastIndexOf(sep)
  return idx === -1 ? s : s.slice(idx + sep.length)
}

const rsplit1 = (s: string, sep: string): readonly [string, string] | readonly [string] => {
  const idx = s.lastIndexOf(sep)
  return idx === -1 ? [s] : [s.slice(0, idx), s.slice(idx + sep.length)]
}

const escapeRegex = (s: string): string => s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")

function posixNormpath(p: string): string {
  if (p === "") return "."
  let initialSlashes = p.startsWith("/") ? 1 : 0
  if (initialSlashes === 1 && p.startsWith("//") && !p.startsWith("///")) {
    initialSlashes = 2
  }
  const newComps: Array<string> = []
  for (const comp of p.split("/")) {
    if (comp === "" || comp === ".") continue
    if (
      comp !== ".." ||
      (initialSlashes === 0 && newComps.length === 0) ||
      (newComps.length > 0 && newComps[newComps.length - 1] === "..")
    ) {
      newComps.push(comp)
    } else if (newComps.length > 0) {
      newComps.pop()
    }
  }
  let out = newComps.join("/")
  if (initialSlashes > 0) out = "/".repeat(initialSlashes) + out
  return out || "."
}

function parseIso(v: unknown): number | null {
  if (typeof v === "number") return asNum(v)
  if (typeof v !== "string") return null
  const s = v.trim()
  if (!s.endsWith("Z")) return null
  const m = ISO_Z_RE.exec(s)
  if (!m) return null
  const y = Number.parseInt(m[1]!, 10)
  const mo = Number.parseInt(m[2]!, 10)
  const d = Number.parseInt(m[3]!, 10)
  const h = Number.parseInt(m[4]!, 10)
  const mi = Number.parseInt(m[5]!, 10)
  const se = Number.parseInt(m[6]!, 10)
  const frac = m[7] ? Number.parseFloat(`0.${m[7]}`) : 0
  if (mo < 1 || mo > 12 || d < 1 || d > 31 || h > 23 || mi > 59 || se > 59) return null
  const dt = new Date(Date.UTC(y, mo - 1, d, h, mi, se, 0))
  if (
    dt.getUTCFullYear() !== y ||
    dt.getUTCMonth() !== mo - 1 ||
    dt.getUTCDate() !== d
  ) {
    return null
  }
  return dt.getTime() / 1000 + frac
}

function delivers(p: string): boolean {
  const low = p.toLowerCase()
  const leaf = lastPart(low, "/")
  if (
    low.startsWith(".agents/") ||
    low.startsWith("coordinator/config/") ||
    low.startsWith("runtime/") ||
    leaf === "agents.md" ||
    leaf === "claude.md" ||
    leaf === "skill.md"
  ) {
    return true
  }
  return !(low.startsWith("evidence/") || low.startsWith("docs/") || low.endsWith(".md"))
}

function restartTs(comments: Iterable<unknown>): number | null {
  let maxTs: number | null = null
  for (const c of comments) {
    if (!isRecord(c)) continue
    const txt = String(c.body ?? "").trim()
    if (!txt.toLowerCase().startsWith("coordinator") || !RESTART_RE.test(txt)) continue
    const ts = parseIso(c.createdAt ?? c.created_at ?? c.ts)
    if (ts !== null && (maxTs === null || ts > maxTs)) maxTs = ts
  }
  return maxTs
}

function strSet(
  raw: unknown,
  def: Set<string> | null,
  name: string,
  unknown: Array<UnknownRecord>
): Set<string> | null {
  if (raw === undefined || raw === null) return def
  const vals = Array.isArray(raw) || isSeq(raw) ? Array.from(raw as Iterable<unknown>) : null
  if (vals !== null && vals.every((x) => typeof x === "string" && x.length > 0)) {
    return new Set(vals as Array<string>)
  }
  unknown.push({ index: -1, event: "config", reason: `bad_${name}` })
  return def
}

function normalizePr(
  raw: UnknownRecord,
  opts?: { repo?: string | null; prNum?: number | null; forcedMerged?: boolean }
): UnknownRecord | null {
  const r = opts?.repo ?? asNonEmptyString(raw.repo)
  const pn =
    opts?.prNum !== undefined && opts.prNum !== null
      ? opts.prNum
      : ticketInt(Object.prototype.hasOwnProperty.call(raw, "number") ? raw.number : raw.pr)
  if (!r || pn === null) return null
  const st = String(raw.state ?? "open").trim().toLowerCase()
  const merged = Boolean(opts?.forcedMerged) || Boolean(raw.merged) || st === "merged"
  const body = typeof raw.body === "string" ? raw.body : null
  const out: UnknownRecord = {
    repo: r,
    number: pn,
    state: merged ? "merged" : st === "open" ? "open" : "closed",
    merged,
    partial: Boolean(raw.partial) || Boolean(body && PARTIAL_YES_RE.test(body))
  }
  for (const k of ["head", "branch", "base", "draft", "loose_fail"] as const) {
    if (Object.prototype.hasOwnProperty.call(raw, k)) out[k] = raw[k]
  }
  if (body !== null) out.body = body
  const tn = ticketInt(raw.ticket)
  if (tn !== null) out.ticket = tn
  if (Array.isArray(raw.files)) {
    out.files = raw.files.filter((x): x is string => typeof x === "string")
  }
  for (const [ak, sk] of [
    ["mergedAt", "merged_at"],
    ["createdAt", "created_at"]
  ] as const) {
    if (Object.prototype.hasOwnProperty.call(raw, ak) || Object.prototype.hasOwnProperty.call(raw, sk)) {
      out[ak] = parseIso(raw[ak] ?? raw[sk])
    }
  }
  return out
}

function putPr(prState: Map<string, UnknownRecord>, norm: UnknownRecord): UnknownRecord {
  const key = `${String(norm.repo)}#${String(norm.number)}`
  const prev = prState.get(key) ?? {}
  const next: UnknownRecord = {
    ...prev,
    ...norm,
    partial: Boolean(prev.partial || norm.partial)
  }
  prState.set(key, next)
  return next
}

type SectionMarker = readonly [number, string, number, string]

function sectionMarkers(
  lines: ReadonlyArray<string>,
  names: ReadonlyMap<string, string>
): Array<SectionMarker> {
  const out: Array<SectionMarker> = []
  for (let i = 0; i < lines.length; i += 1) {
    const line = lines[i]!
    const mh = HEADING_RE.exec(line)
    if (mh && mh[1] && mh[2] !== undefined) {
      const cleaned = mh[2]
        .trim()
        .replace(/^\*+|\*+$/g, "")
        .trim()
        .replace(/:+$/, "")
        .trim()
      const k = canon(cleaned)
      const hit = names.get(k)
      if (hit !== undefined) {
        out.push([i, hit, mh[1].length, ""])
      }
    } else if (!mh) {
      const ml = LABEL_LINE_RE.exec(line)
      if (ml && ml[1] !== undefined && ml[2] !== undefined) {
        const k = canon(ml[1])
        const hit = names.get(k)
        if (hit !== undefined) {
          out.push([i, hit, 0, ml[2]])
        }
      }
    }
  }
  return out
}

function sectionText(
  lines: ReadonlyArray<string>,
  markers: ReadonlyArray<SectionMarker>,
  found: SectionMarker,
  stopUnindented = false
): string {
  const [si, , lvl, rest] = found
  let nxt = lines.length
  for (const m of markers) {
    if (m[0] > si && m[0] < nxt) nxt = m[0]
  }
  if (lvl || !stopUnindented) {
    let end = nxt
    if (lvl) {
      for (let j = si + 1; j < nxt; j += 1) {
        const h = HEADING_RE.exec(lines[j]!)
        if (h && h[1] && h[1].length <= lvl) {
          end = j
          break
        }
      }
    }
    return [rest, ...lines.slice(si + 1, end)]
      .join("\n")
      .replace(COMMENT_RE, "")
      .trim()
  }
  const body: Array<string> = [rest]
  const pend: Array<string> = []
  for (const ln of lines.slice(si + 1, nxt)) {
    const t = ln.trim()
    if (!t) {
      pend.push(ln)
    } else if (/^\s/.test(ln[0] ?? "") || t[0] === "-" || t[0] === "*" || t[0] === "+") {
      body.push(...pend)
      pend.length = 0
      body.push(ln)
    } else {
      break
    }
  }
  return body.join("\n").replace(COMMENT_RE, "").trim()
}

export function templateStatus(
  body: string,
  template: Iterable<string> = DEFAULT_TEMPLATE,
  openOnly: Iterable<string> = DEFAULT_OPEN_ONLY
): Record<string, string> {
  const openSet = new Set(openOnly)
  const lines = splitLines(body)
  const tmpl = Array.from(template)
  const nameMap = new Map<string, string>()
  for (let i = tmpl.length - 1; i >= 0; i -= 1) {
    const s = tmpl[i]!
    nameMap.set(canon(s), s)
  }
  const markers = sectionMarkers(lines, nameMap)
  const out: Record<string, string> = {}
  for (const s of tmpl) {
    if (openSet.has(s)) continue
    const f = markers.find((m) => m[1] === s)
    if (!f) {
      out[s] = "missing"
    } else {
      out[s] = sectionText(lines, markers, f) ? "ok" : "empty"
    }
  }
  return out
}

function splitLabels(rawLabels: Iterable<unknown>): readonly [Record<string, Array<string>>, boolean] {
  const groups: Record<string, Array<string>> = {
    stage: [],
    hold: [],
    priority: [],
    type: [],
    builder: [],
    reviewer: []
  }
  let parked = false
  for (const item of rawLabels) {
    const name = isRecord(item) ? item.name : item
    if (typeof name !== "string") continue
    const s = name.trim()
    if (!s) continue
    if (s.toLowerCase() === HOLD_LABEL) {
      groups.hold!.push("hold")
    } else if (s.toLowerCase() === PARK_LABEL) {
      parked = true
    } else {
      const [prefix, sep, val] = partition1(s, ":")
      if (sep && prefix in groups && val) {
        groups[prefix]!.push(val)
      }
    }
  }
  return [groups, parked]
}

function cleanScopeToken(raw: string): string | null {
  let t = raw.trim()
  if (t.startsWith("./")) t = t.slice(2)
  if (
    !t ||
    t.startsWith("-") ||
    t.startsWith("/") ||
    t.includes("://") ||
    SCOPE_BAD_CHARS_RE.test(t)
  ) {
    return null
  }
  const [base] = partition1(t, "::")
  if (!base || base.split("/").includes("..") || PROSE_SLASH_WORDS.has(base.toLowerCase())) {
    return null
  }
  if (base.includes("/")) {
    const segs = base.split("/").filter((s) => s.length > 0)
    return segs.length > 0 && !segs.some((s) => s === "." || s === "..") ? t : null
  }
  return SCOPE_EXT_RE.test(base) ? t : null
}

const IN_HEADER_RE = /^(?:\*\*)?In(?:\*\*)?\s*(?::|$)/
const IN_PREFIX_RE = /^(?:\*\*)?In(?:\*\*)?\s*:?\s*/
const IN_STOP_RE = /^(?:\*\*)?(?:Out|Size|Non-goals)(?:\*\*)?\s*:|^#/
const BULLET_RE = /^(?:[-*+]|\d+[.)])\s+(.*)$/

export function extractScopeEntries(body: string): ReadonlyArray<string> {
  const cleanBody = body.replace(DETAILS_RE, "").replace(COMMENT_RE, "")
  const lines = splitLines(cleanBody)
  const nameMap = new Map<string, string>([
    [canon("Scope and non-goals"), "Scope"],
    [canon("Scope"), "Scope"]
  ])
  const markers = sectionMarkers(lines, nameMap)
  const m = markers.find((x) => x[1] === "Scope")
  const secLines = m ? splitLines(sectionText(lines, markers, m)) : lines
  const inIdx = secLines.findIndex((ln) => IN_HEADER_RE.test(ln.trim()))
  let inLines: Array<string>
  if (inIdx !== -1) {
    const first = secLines[inIdx]!.trim().replace(IN_PREFIX_RE, "")
    inLines = first ? [first] : []
    for (const ln of secLines.slice(inIdx + 1)) {
      if (IN_STOP_RE.test(ln.trim())) break
      inLines.push(ln)
    }
  } else if (m !== undefined) {
    inLines = []
    for (const ln of secLines) {
      if (IN_STOP_RE.test(ln.trim())) break
      inLines.push(ln)
    }
  } else {
    return []
  }

  const found: Array<string> = []
  for (const rawLn of inLines) {
    const s = rawLn.trim()
    const lowDot = s.toLowerCase().replace(/[.:]+$/, "")
    if (!s || lowDot === "none" || lowDot === "n/a" || lowDot === "nil" || lowDot === "-") {
      continue
    }
    const mBul = BULLET_RE.exec(s)
    const entry = mBul && mBul[1] !== undefined ? mBul[1].trim() : s
    if (entry.includes("`")) {
      const head = entry.startsWith("`") ? partition1(entry, ": ")[0] : entry
      for (const tokMatch of head.matchAll(/`([^`\s]+)`/g)) {
        const clean = cleanScopeToken(tokMatch[1]!)
        if (clean) found.push(clean)
      }
    } else {
      const head = entry.split(SCOPE_BARE_SPLIT_RE)[0]!.trim()
      const parts = head
        .split(",")
        .map((p) => p.trim())
        .filter((p) => p.length > 0)
      if (parts.length > 0 && parts.every((p) => cleanScopeToken(p) !== null)) {
        for (const p of parts) {
          const clean = cleanScopeToken(p)
          if (clean) found.push(clean)
        }
      }
    }
  }
  return Array.from(new Set(found))
}

export function extractScope(body: string): ReadonlyArray<string> {
  return extractScopeEntries(body).filter((t) => {
    if (
      t.startsWith("evidence/") ||
      t.startsWith("docs/") ||
      t.startsWith("evals/harbor/tasks/") ||
      t.endsWith(".md")
    ) {
      return false
    }
    if (t.split("/").includes("fixtures")) return false
    const leaf = lastPart(t, "/")
    if (leaf.includes("proof")) return false
    return true
  })
}

function parseClaim(raw: string): readonly [string, ReadonlySet<string>] | null {
  if (typeof raw !== "string" || !raw.trim()) return null
  const [pathPart, sep, fnPart] = partition1(raw.trim(), "::")
  if (pathPart.startsWith("/") || pathPart.split("/").includes("..")) return null
  const norm = posixNormpath(pathPart)
  if (norm === "." || norm === ".." || norm.startsWith("../")) return null
  const dirPart = pathPart.endsWith("/") && !norm.endsWith("/") ? `${norm}/` : norm
  const funcs = sep
    ? new Set(
        fnPart
          .split(",")
          .map((f) => f.trim())
          .filter((f) => f.length > 0)
      )
    : new Set<string>()
  return [dirPart, funcs]
}

function narrowed(entries: Iterable<string>): ReadonlyArray<string> {
  const parsed: Array<readonly [string, readonly [string, ReadonlySet<string>] | null]> = []
  const narrow = new Set<string>()
  for (const e of entries) {
    const p = parseClaim(e)
    parsed.push([e, p])
    if (p !== null && p[1].size > 0) narrow.add(p[0])
  }
  const out = new Set<string>()
  for (const [raw, p] of parsed) {
    if (!(p !== null && p[1].size === 0 && narrow.has(p[0]))) {
      out.add(raw)
    }
  }
  return Array.from(out)
}

function overlaps(a: string, b: string): boolean {
  const pa = parseClaim(a)
  const pb = parseClaim(b)
  if (!pa || !pb) return false
  const [xa, fa] = pa
  const [xb, fb] = pb
  if (xa === xb) {
    if (fa.size === 0 || fb.size === 0) return true
    for (const f of fa) {
      if (fb.has(f)) return true
    }
    return false
  }
  return (xa.endsWith("/") && xb.startsWith(xa)) || (xb.endsWith("/") && xa.startsWith(xb))
}

function approvalReason(body: string, comments: Iterable<unknown>): string | null {
  const stripped = body.replace(FENCED_RE, " ").replace(/^\s*#{1,6}\s+.*$/gm, " ")
  const parts = stripped
    .split(/(?<=[.!?])\s+|\n\s*\n/)
    .map((p) => p.trim().split(/\s+/).join(" "))
    .filter((p) => p.length > 0)
  const hits = parts.filter((s) => {
    const low = s.toLowerCase()
    return (
      (low.includes("only after") ||
        low.includes("build only after") ||
        low.includes("before building")) &&
      (low.includes("review") || low.includes("approval") || low.includes("verdict"))
    )
  })
  if (hits.length === 0) return null
  for (const c of comments) {
    if (isRecord(c) && String(c.body ?? "").includes("VERDICT: PASS")) return null
  }
  return `the body requires an approval before building: "${hits[0]}"`
}

function shapeError(raw: unknown): readonly [string | null, UnknownRecord, string | null] {
  if (!isRecord(raw)) return [null, {}, "not_a_mapping"]
  const ev = asNonEmptyString(raw.event)
  if (ev === null) return [null, {}, "missing_event"]
  const data = raw.data
  if (data !== undefined && data !== null && !isRecord(data)) return [ev, {}, "bad_data"]
  if (!KNOWN_EVENTS.has(ev)) return [ev, {}, "unknown_event"]
  for (const f of ["ticket", "pr"] as const) {
    const v = raw[f]
    if (
      v !== undefined &&
      v !== null &&
      ((typeof v !== "number" && typeof v !== "string") ||
        (typeof v === "number" && !Number.isInteger(v)) ||
        (typeof v === "string" && asciiPosInt(v) === null))
    ) {
      return [ev, {}, `bad_${f}`]
    }
  }
  const item = raw.item
  if (
    item !== undefined &&
    item !== null &&
    typeof item !== "string" &&
    !(typeof item === "number" && Number.isInteger(item))
  ) {
    return [ev, {}, "bad_item"]
  }
  const d: UnknownRecord = isRecord(data) ? data : {}
  const repo = asNonEmptyString(raw.repo)
  const tnum = ticketInt(raw.ticket)
  const pnum = ticketInt(raw.pr)
  if (ev === "claim") {
    const act = d.action
    if (act !== "acquire" && act !== "handover" && act !== "stuck" && act !== "release") {
      return [ev, d, "bad_claim_action"]
    }
    if (!asNonEmptyString(d.claim_id)) return [ev, d, "bad_claim_id"]
    if (act !== "release") {
      if (!repo || tnum === null) return [ev, d, "bad_claim_target"]
      const hasFiles = Object.prototype.hasOwnProperty.call(d, "files")
      if (
        (hasFiles && (!Array.isArray(d.files) || !d.files.every((f) => typeof f === "string"))) ||
        (act === "acquire" && !hasFiles)
      ) {
        return [ev, d, "bad_claim_files"]
      }
    }
  } else if (ev === "claim_released" && !asNonEmptyString(d.claim_id) && !(repo && tnum !== null)) {
    return [ev, d, "bad_claim_released"]
  } else if (
    ((ev === "ticket_opened" || ev === "ticket_started" || ev === "ticket_closed") &&
      (!repo || tnum === null)) ||
    ((ev === "merged" || ev === "partial_merged" || ev === "merged_outside_lane") &&
      (!repo || pnum === null))
  ) {
    return [ev, d, `bad_${ev}_target`]
  } else if (
    (ev === "start_refused" || ev === "ticket_parked") &&
    (!repo || tnum === null || !asNonEmptyString(d.reason))
  ) {
    return [ev, d, `bad_${ev}`]
  }
  return [ev, d, null]
}

function extractInputs(
  state: unknown
): readonly [Iterable<unknown>, UnknownRecord, Array<UnknownRecord>] {
  if (isRecord(state)) {
    const hasEvents = Object.prototype.hasOwnProperty.call(state, "events")
    if (!hasEvents && isRecord(state.tickets) && isRecord(state.open_prs) && isRecord(state.merged_prs)) {
      // Fall through to normal record handling below (rows defaults to [])
    }
    const evs = hasEvents ? state.events : (state.rows ?? [])
    if (evs === null || evs === undefined) return [[], state, []]
    if (Array.isArray(evs) || isSeq(evs)) return [evs as Iterable<unknown>, state, []]
    return [[], state, [{ index: -1, event: null, reason: "bad_events" }]]
  }
  if (Array.isArray(state) || isSeq(state)) {
    return [state as Iterable<unknown>, {}, []]
  }
  return [[], {}, [{ index: -1, event: null, reason: "bad_state" }]]
}

interface TicketStoreRec {
  state: string
  labels: Array<unknown>
  labels_known?: boolean
  loose_requeues: number
  attempts: number
  explicit?: boolean
  title?: string
  key?: string | null
  body?: string
  template_ok?: boolean
  fresh?: boolean
  blockedBy?: unknown
  blockers?: unknown
  comments?: Array<unknown>
  pulls?: Array<UnknownRecord>
  priority_override?: number
  scope?: ReadonlyArray<string>
}

function ensureTicket(
  tickets: Map<string, TicketStoreRec>,
  repo: string,
  num: number,
  labels?: Array<unknown>
): TicketStoreRec {
  const key = `${repo}#${num}`
  let rec = tickets.get(key)
  if (!rec) {
    rec = {
      state: "OPEN",
      labels: labels ? [...labels] : [],
      loose_requeues: 0,
      attempts: 0
    }
    tickets.set(key, rec)
  }
  return rec
}

function mergeCandidate(
  store: Map<string, TicketStoreRec>,
  raw: unknown,
  idx: number,
  unknown: Array<UnknownRecord>
): string | null {
  if (!isRecord(raw)) {
    unknown.push({ index: idx, event: "candidate", reason: "bad_candidate" })
    return null
  }
  const repo =
    asNonEmptyString(raw.repo) ??
    (isRecord(raw.repository) ? asNonEmptyString(raw.repository.nameWithOwner) : null)
  const num = ticketInt(Object.prototype.hasOwnProperty.call(raw, "ticket") ? raw.ticket : raw.number)
  if (!repo || num === null) {
    unknown.push({ index: idx, event: "candidate", reason: "bad_candidate_target" })
    return null
  }
  const rec = ensureTicket(store, repo, num)
  rec.explicit = true
  if (typeof raw.state === "string") rec.state = raw.state.toUpperCase()
  if (typeof raw.title === "string") rec.title = raw.title
  if (typeof raw.key === "string") rec.key = raw.key
  if (typeof raw.body === "string") rec.body = raw.body
  if (typeof raw.template_ok === "boolean") rec.template_ok = raw.template_ok
  if (typeof raw.fresh === "boolean") rec.fresh = raw.fresh
  if (Object.prototype.hasOwnProperty.call(raw, "blockedBy")) rec.blockedBy = raw.blockedBy
  if (Object.prototype.hasOwnProperty.call(raw, "blockers")) rec.blockers = raw.blockers
  if (Array.isArray(raw.labels)) {
    rec.labels = [...raw.labels]
    rec.labels_known = true
  }
  if (Array.isArray(raw.comments)) rec.comments = [...raw.comments]
  if (Array.isArray(raw.pulls)) {
    rec.pulls = raw.pulls
      .filter((p): p is UnknownRecord => isRecord(p))
      .map((p) => normalizePr(p, { repo }))
      .filter((p): p is UnknownRecord => p !== null)
  }
  const att = asInt(raw.attempts, 0)
  if (att !== null) rec.attempts = Math.max(rec.attempts, att)
  if (typeof raw.priority === "number" && Number.isInteger(raw.priority)) {
    rec.priority_override = raw.priority
  }
  const sc = Array.isArray(raw.scope) ? raw.scope : Array.isArray(raw.files) ? raw.files : null
  if (sc !== null) {
    rec.scope = sc.filter((s): s is string => typeof s === "string" && s.length > 0)
  }
  return `${repo}#${num}`
}

function checkBlockers(
  repo: string,
  num: number,
  rec: TicketStoreRec,
  rcfg: UnknownRecord,
  closedTickets: Set<string>,
  closedPrs: Set<string>,
  knownRefs: Map<string, string>,
  keyMap: Map<string, number>,
  pullsByTicket: Map<string, Array<UnknownRecord>>
): readonly [string | null, string | null, readonly [string, string] | null] {
  const openBlockers: Array<readonly [string, number]> = []
  const rawBb = rec.blockedBy
  if (isRecord(rawBb) && Array.isArray(rawBb.nodes)) {
    const nodes = rawBb.nodes
    const tot = asInt(rawBb.totalCount, 0)
    if (tot !== null && tot > nodes.length) {
      return [`blocker list truncated (${nodes.length} of ${tot})`, "blocked", null]
    }
    for (const node of nodes) {
      if (!isRecord(node)) return ["unreadable blocker entry", "blocked", null]
      if (String(node.state ?? "OPEN").toUpperCase() !== "OPEN") continue
      const bNum = ticketInt(node.number)
      if (bNum === null) return ["unreadable blocker entry", "blocked", null]
      const repField = isRecord(node.repository)
        ? asNonEmptyString(node.repository.nameWithOwner)
        : null
      const urlMatch = typeof node.url === "string" ? ISSUE_URL_RE.exec(node.url) : null
      const bRepo = repField ?? (urlMatch && urlMatch[1] ? urlMatch[1] : repo)
      if (!closedTickets.has(`${bRepo}#${bNum}`)) openBlockers.push([bRepo, bNum])
    }
  } else if (Array.isArray(rec.blockers)) {
    for (const b of rec.blockers) {
      if (isRecord(b) && String(b.state ?? "OPEN").toUpperCase() === "OPEN") {
        const bn = ticketInt(b.number ?? b.ticket)
        if (bn === null) return ["unreadable blocker entry", "blocked", null]
        const br = asNonEmptyString(b.repo) ?? repo
        if (!closedTickets.has(`${br}#${bn}`)) openBlockers.push([br, bn])
      } else if (typeof b === "number" && Number.isInteger(b)) {
        if (!closedTickets.has(`${repo}#${b}`)) openBlockers.push([repo, b])
      }
    }
  }

  const textReasons: Array<string> = []
  const textOpen: Array<readonly [string, number]> = []
  const unresolved: Array<string> = []
  const body = rec.body
  if (typeof body === "string" && body.length > 0) {
    const lines = splitLines(body.replace(DETAILS_RE, " ").replace(FENCED_RE, " "))
    const nameMap = new Map<string, string>()
    for (const s of [...DEFAULT_TEMPLATE, "Requires"]) {
      nameMap.set(canon(s), s)
    }
    const markers = sectionMarkers(lines, nameMap)
    const parts: Array<string> = []
    for (const w of ["Blocked by", "Requires"] as const) {
      const m = markers.find((x) => x[1] === w)
      if (!m) continue
      const t = sectionText(lines, markers, m, true).replace(COMMENT_RE, "").trim()
      if (!t) continue
      const firstLine = splitLines(t)[0]!.trim().toLowerCase().replace(/[.:]+$/, "")
      if (firstLine !== "none" && firstLine !== "n/a" && firstLine !== "nil" && firstLine !== "-") {
        parts.push(t)
      }
    }
    const joined = parts.join("\n")
    if (joined) {
      const seenRefs = new Set<string>()
      const chk = (tr: string, tn: number, lbl: string): void => {
        const k = `${tr}#${tn}`
        if (seenRefs.has(k)) return
        seenRefs.add(k)
        const kr = knownRefs.get(k)
        if (!closedTickets.has(k) && !closedPrs.has(k) && kr !== "closed" && kr !== "merged") {
          textReasons.push(`${lbl} is still open`)
          textOpen.push([tr, tn])
        }
      }
      const masked = joined.replace(REPO_REF_RE, " ")
      for (const m of joined.matchAll(REPO_REF_RE)) {
        chk(m[1]!, Number.parseInt(m[2]!, 10), `${m[1]}#${m[2]}`)
      }
      const rkey = asNonEmptyString(rcfg.key)
      if (rkey) {
        const keyRe = new RegExp(`\\b${escapeRegex(rkey)}-([0-9]+)\\b`, "g")
        for (const m of masked.matchAll(keyRe)) {
          const kn = `${rkey}-${m[1]}`
          const res = keyMap.get(`${repo}#${kn}`)
          if (res === undefined) {
            textReasons.push(`${kn} is still open`)
            unresolved.push(kn)
          } else {
            chk(repo, res, `${kn} (#${res})`)
          }
        }
      }
      for (const m of masked.matchAll(BARE_REF_RE)) {
        const n = Number.parseInt(m[1]!, 10)
        chk(repo, n, `${repo}#${n}`)
      }
    }
    const approval = approvalReason(body, rec.comments ?? [])
    if (approval) return [approval, "approval_required", null]
  }

  let stack: readonly [string, string] | null = null
  const allOpenMap = new Map<string, readonly [string, number]>()
  for (const it of [...openBlockers, ...textOpen]) {
    const k = `${it[0]}#${it[1]}`
    if (!allOpenMap.has(k)) allOpenMap.set(k, it)
  }
  const allOpen = Array.from(allOpenMap.values())
  if (
    unresolved.length === 0 &&
    allOpen.length === 1 &&
    allOpen[0]![0].toLowerCase() === repo.toLowerCase() &&
    allOpen[0]![1] !== num
  ) {
    const bKey = `${allOpen[0]![0]}#${allOpen[0]![1]}`
    const bPulls = (pullsByTicket.get(bKey) ?? []).filter((p) => p.state === "open")
    if (bPulls.length === 1) {
      const bp = bPulls[0]!
      const head = asNonEmptyString(bp.head)
      const branch = asNonEmptyString(bp.branch)
      const blines = new Set(
        splitLines(
          String(bp.body ?? "")
            .replace(DETAILS_RE, " ")
            .replace(FENCED_RE, " ")
        ).map((ln) => ln.trim())
      )
      if (
        bp.draft !== true &&
        (bp.base || "main") === "main" &&
        head &&
        SHA_RE.test(head) &&
        branch &&
        BRANCH_RE.test(branch) &&
        blines.has(`Builder check: PASS ${head}`) &&
        !blines.has(`Builder check: FAIL ${head}`)
      ) {
        stack = [`origin/${branch}`, `${String(bp.number)}:${head}`]
      }
    }
  }

  if (openBlockers.length > 0 && !stack) {
    const obStr = openBlockers.map(([r, n]) => `${r}#${n}`).join(", ")
    const suffix = textReasons.length > 0 ? `; text blockers: ${textReasons.join("; ")}` : ""
    return [`blocked by open ${obStr}${suffix}`, "blocked", null]
  }
  if (textReasons.length > 0 && !stack) {
    return [`text blockers: ${textReasons.join("; ")}`, "blocked", null]
  }
  return [null, null, stack]
}

interface ActiveRunEntry {
  ts: number
  att: string | null
  keys: Set<string>
}

interface ClaimEntry {
  repo: string
  ticket: number
  files: ReadonlyArray<string>
  thread: string | null
  ts: number
  lease: number | null
  expires_at: number | null
}

interface RefusalHistEntry {
  reason: string
  count: number
  last_pass: number | null
  last_tick: number
  parked: boolean
  parked_reason?: string
}

export function ready(state: unknown): Ready {
  const [rawEvents, meta, unknown] = extractInputs(state)
  if (unknown.length > 0) {
    return { start: [], refused: [], parked: [], events: [], unknown }
  }

  const now = asNum(meta.now)
  const explicitPass = asInt(meta.pass_no)
  for (const [k, val] of [
    ["now", now],
    ["pass_no", explicitPass]
  ] as const) {
    if (meta[k] !== undefined && meta[k] !== null && val === null) {
      return {
        start: [],
        refused: [],
        parked: [],
        events: [],
        unknown: [...unknown, { index: -1, event: null, reason: `bad_${k}` }]
      }
    }
  }

  const parkAfter = asInt(meta.park_after) ?? DEFAULT_PARK_AFTER
  const parkLabel = asNonEmptyString(meta.park_label) ?? PARK_LABEL

  const rawCfg = meta.config ?? meta.cfg
  const cfgMap: UnknownRecord = isRecord(rawCfg) ? rawCfg : {}
  const reposCfg: Record<string, UnknownRecord> = {}
  for (const [k, v] of Object.entries(DEFAULT_REPOS)) {
    reposCfg[k] = { ...v }
  }
  if (isRecord(cfgMap.repos)) {
    for (const [rn, rv] of Object.entries(cfgMap.repos)) {
      if (isRecord(rv)) {
        reposCfg[rn] = { ...(reposCfg[rn] ?? {}), ...rv }
      }
    }
  }

  const rawTmpl = cfgMap.template
  const tmplOk = Array.isArray(rawTmpl) && rawTmpl.every((x) => typeof x === "string")
  const templateSecs = tmplOk ? (rawTmpl as Array<string>) : DEFAULT_TEMPLATE
  if (rawTmpl !== undefined && rawTmpl !== null && !tmplOk) {
    unknown.push({ index: -1, event: "config", reason: "bad_template" })
  }

  const openOnlySecs =
    strSet(cfgMap.openOnlySections, new Set(DEFAULT_OPEN_ONLY), "openOnlySections", unknown) ??
    new Set(DEFAULT_OPEN_ONLY)
  const lblCfg: UnknownRecord = isRecord(cfgMap.labels) ? cfgMap.labels : {}
  const validTypes =
    strSet(lblCfg.type, new Set(VALID_TYPES), "label_type", unknown) ?? new Set(VALID_TYPES)
  const validStages =
    strSet(lblCfg.stage, new Set(VALID_STAGES), "label_stage", unknown) ?? new Set(VALID_STAGES)
  const validPrios =
    strSet(lblCfg.priority, new Set(VALID_PRIORITIES), "label_priority", unknown) ??
    new Set(VALID_PRIORITIES)
  const vbRaw = strSet(lblCfg.builder, null, "label_builder", unknown)
  const validReviewers = strSet(lblCfg.reviewer, null, "label_reviewer", unknown)
  const validBuilders =
    vbRaw !== null ? new Set([...vbRaw, ...Object.keys(LEGACY_BUILDERS)]) : null

  const tickets = new Map<string, TicketStoreRec>()
  const keyMap = new Map<string, number>()
  const knownRefs = new Map<string, string>()
  const prState = new Map<string, UnknownRecord>()
  const prVerdict = new Map<string, string>()
  const claimsActive = new Map<string, ClaimEntry>()
  const leaseLimits = new Map<string, number>()
  const activeRuns = new Map<string, Map<string, ActiveRunEntry>>()
  const runIdx = new Map<string, readonly [string, string]>()
  const refusalHist = new Map<string, RefusalHistEntry>()
  const wastedRuns = new Map<string, Set<string>>()
  const closedTickets = new Set<string>()
  const closedPrs = new Set<string>()
  const corruptRepos = new Set<string>()
  let tickCount = 0
  let lastTs = 0.0
  let latestSlots: { live?: number; cap?: number } = {}

  const runAliasKey = (tag: string, val: unknown): string | null => {
    if (tag === "i") {
      if (val === undefined || val === null) return null
      return `i:${typeof val === "number" ? "n" : "s"}:${String(val)}`
    }
    return typeof val === "string" && val.length > 0 ? `${tag}:${val}` : null
  }

  const registerRun = (
    tk: string,
    rid: string,
    tsVal: number,
    attS: string | null,
    itemV: unknown,
    thrV: string | null
  ): void => {
    let bucket = activeRuns.get(tk)
    if (!bucket) {
      bucket = new Map()
      activeRuns.set(tk, bucket)
    }
    let run = bucket.get(rid)
    if (!run) {
      run = { ts: tsVal, att: attS, keys: new Set() }
      bucket.set(rid, run)
    }
    if (tsVal > 0 && run.ts <= 0) run.ts = tsVal
    if (attS) run.att = attS
    for (const [tag, val] of [
      ["a", attS],
      ["i", itemV],
      ["t", thrV]
    ] as const) {
      const rk = runAliasKey(tag, val)
      if (rk !== null) {
        run.keys.add(rk)
        runIdx.set(rk, [tk, rid])
      }
    }
  }

  const retireRun = (tk: string, rid: string): void => {
    const bucket = activeRuns.get(tk)
    if (!bucket) return
    const run = bucket.get(rid)
    if (!run) return
    bucket.delete(rid)
    for (const rk of run.keys) {
      const hit = runIdx.get(rk)
      if (hit && hit[0] === tk && hit[1] === rid) runIdx.delete(rk)
    }
    if (bucket.size === 0) activeRuns.delete(tk)
  }

  const clearRuns = (tk: string): void => {
    const bucket = activeRuns.get(tk)
    if (!bucket) return
    for (const rid of Array.from(bucket.keys())) retireRun(tk, rid)
  }

  const dropClaims = (repo: string, num: number): void => {
    for (const [k, c] of Array.from(claimsActive.entries())) {
      if (c.repo === repo && c.ticket === num) claimsActive.delete(k)
    }
  }

  let idx = -1
  for (const raw of rawEvents) {
    idx += 1
    const [ev, d, err] = shapeError(raw)
    if (err !== null || ev === null) {
      unknown.push({ index: idx, event: ev, reason: err })
      if (ev && CRITICAL_STATE_EVS.has(ev)) {
        const errRepo = isRecord(raw) ? asNonEmptyString(raw.repo) : null
        corruptRepos.add(errRepo ?? "*")
      }
      continue
    }
    const recRaw = raw as UnknownRecord
    const ts = asNum(recRaw.ts)
    if (ts !== null && ts > lastTs) lastTs = ts
    const repo = asNonEmptyString(recRaw.repo)
    const tnum = ticketInt(recRaw.ticket)
    const pnum = ticketInt(recRaw.pr)
    const att = recRaw.attempt
    const thr = asNonEmptyString(recRaw.thread)
    const item = recRaw.item

    if (ev === "start_pass" || ev === "tick") {
      if (d.checkpoint === true && Array.isArray(d.seen)) {
        const cpPass = asInt(d.pass)
        const cpTick = asInt(d.tick, 0)
        for (const e of d.seen) {
          if (Array.isArray(e) && e.length === 3) {
            const er = asNonEmptyString(e[0])
            const en = ticketInt(e[1])
            const ersn = asNonEmptyString(e[2])
            if (er && en !== null && ersn) {
              const h = refusalHist.get(`${er}#${en}`)
              if (h && h.reason === ersn) {
                h.count += 1
                if (cpPass !== null) h.last_pass = cpPass
                if (cpTick !== null) h.last_tick = cpTick
              }
            }
          }
        }
      } else {
        tickCount += 1
      }
    } else if (ev === "slots") {
      const ls = asInt(d.live, -Infinity)
      const cs = asInt(d.cap, -Infinity)
      if (ls !== null && cs !== null) latestSlots = { live: ls, cap: cs }
    } else if (ev === "claim_lease_learned" && isRecord(d.limits)) {
      for (const [k, v] of Object.entries(d.limits)) {
        const fv = asNum(v)
        if (fv !== null && fv > 0) leaseLimits.set(k, fv)
      }
    } else if (ev === "claim") {
      const cid = String(d.claim_id)
      if (d.action === "release") {
        claimsActive.delete(cid)
      } else if (repo && tnum !== null) {
        const prev = claimsActive.get(cid)
        const files = Array.isArray(d.files) ? (d.files as Array<string>) : []
        const exp = asNum(d.expires_at)
        const lv = asNum(d.lease)
        claimsActive.set(cid, {
          repo,
          ticket: tnum,
          files: files.length > 0 ? narrowed(files) : (prev ? prev.files : []),
          thread: thr ?? asNonEmptyString(d.thread) ?? (prev ? prev.thread : null),
          ts: ts !== null ? ts : (prev ? prev.ts : 0.0),
          lease: lv !== null ? lv : (prev ? prev.lease : null),
          expires_at:
            exp === null && prev && ts === null ? prev.expires_at : exp
        })
      }
    } else if (ev === "claim_released") {
      const cid = asNonEmptyString(d.claim_id)
      if (cid) claimsActive.delete(cid)
      else if (repo && tnum !== null) dropClaims(repo, tnum)
    } else if (ev === "ticket_opened" && repo && tnum !== null) {
      const tkey = asNonEmptyString(d.key)
      if (tkey) keyMap.set(`${repo}#${tkey}`, tnum)
      const rec = ensureTicket(tickets, repo, tnum)
      const rawOl = d.labels
      rec.state = "OPEN"
      rec.labels = Array.isArray(rawOl)
        ? rawOl.filter((x): x is string => typeof x === "string")
        : []
      rec.labels_known = true
      rec.key = tkey ?? rec.key
      if (typeof d.body === "string") {
        rec.body = d.body
      } else {
        rec.template_ok = typeof d.template_ok === "boolean" ? d.template_ok : true
      }
      if (Array.isArray(d.scope)) {
        rec.scope = d.scope.filter((x): x is string => typeof x === "string")
      }
      const k = `${repo}#${tnum}`
      closedTickets.delete(k)
      knownRefs.set(k, "open")
      refusalHist.delete(k)
    } else if (ev === "ticket_updated" && repo && tnum !== null) {
      const rec = ensureTicket(tickets, repo, tnum)
      let changed = false
      if (Array.isArray(d.labels)) {
        const newL = d.labels.filter((x): x is string => typeof x === "string")
        if (JSON.stringify(newL) !== JSON.stringify(rec.labels)) {
          rec.labels = newL
          rec.labels_known = true
          changed = true
        }
      }
      if (typeof d.body === "string" && d.body !== rec.body) {
        rec.body = d.body
        changed = true
      }
      if (typeof d.state === "string") {
        const ns = d.state.toUpperCase()
        if (ns !== rec.state) {
          rec.state = ns
          changed = true
          if (ns === "OPEN") closedTickets.delete(`${repo}#${tnum}`)
        }
      }
      if (changed) refusalHist.delete(`${repo}#${tnum}`)
    } else if (ev === "ticket_unparked" && repo && tnum !== null) {
      refusalHist.delete(`${repo}#${tnum}`)
      wastedRuns.delete(`${repo.toLowerCase()}#${tnum}`)
    } else if (ev === "ticket_closed" && repo && tnum !== null) {
      const k = `${repo}#${tnum}`
      closedTickets.add(k)
      knownRefs.set(k, "closed")
      clearRuns(k)
      refusalHist.delete(k)
      dropClaims(repo, tnum)
      const rec = tickets.get(k)
      if (rec) rec.state = "CLOSED"
    } else if (ev === "ticket_started" && repo && tnum !== null) {
      const rec = ensureTicket(tickets, repo, tnum)
      const attN = asInt(att) ?? rec.attempts + 1
      rec.attempts = Math.max(rec.attempts + 1, attN)
      if (Array.isArray(d.scope)) {
        rec.scope = d.scope.filter((x): x is string => typeof x === "string")
      }
      if (asNonEmptyString(d.taskType) && !rec.labels_known) {
        rec.labels = ["stage:todo", `type:${String(d.taskType)}`]
        rec.labels_known = true
      }
      const attS = `ticket:${repo}#${tnum}:a${attN}`
      const k = `${repo}#${tnum}`
      registerRun(k, attS, ts ?? 0.0, attS, item, thr)
      refusalHist.delete(k)
    } else if (ev === "enqueued" || ev === "attempt_started" || ev === "launched") {
      let tk: string | null = null
      if (repo && tnum !== null) {
        tk = `${repo}#${tnum}`
      } else if (typeof att === "string") {
        const m = REQ_TICKET_RE.exec(att)
        if (m && m[1] && m[2]) tk = `${m[1]}#${Number.parseInt(m[2], 10)}`
      }
      const rk = recRaw.kind
      if (
        tk !== null &&
        rk !== "gate" &&
        rk !== "review" &&
        rk !== "fix" &&
        rk !== "prereview" &&
        (ev !== "enqueued" || rk === undefined || rk === null || rk === "build")
      ) {
        const attS =
          typeof att === "string"
            ? att
            : asInt(att) !== null
              ? `ticket:${tk}:a${att}`
              : null
        let hit: readonly [string, string] | undefined
        for (const [tag, val] of [
          ["a", attS],
          ["i", item],
          ["t", thr]
        ] as const) {
          const ak = runAliasKey(tag, val)
          if (ak !== null && runIdx.has(ak)) {
            hit = runIdx.get(ak)
            break
          }
        }
        const rid =
          hit && hit[0] === tk
            ? hit[1]
            : attS ??
              (item !== undefined && item !== null
                ? `item:${String(item)}`
                : thr
                  ? `thr:${thr}`
                  : `seq:${idx}`)
        registerRun(tk, rid, ts ?? 0.0, attS, item, thr)
      }
    } else if (
      ev === "attempt_ended" ||
      ev === "job_ended" ||
      ev === "thread_ended" ||
      ev === "dropped" ||
      ev === "launch_failed" ||
      ev === "run_reaped" ||
      ev === "dead_run_reported"
    ) {
      const attK =
        typeof att === "string"
          ? att
          : repo && tnum !== null && asInt(att) !== null
            ? `ticket:${repo}#${tnum}:a${att}`
            : ev === "run_reaped" || ev === "dead_run_reported"
              ? asNonEmptyString(d.run_id)
              : null
      let hit: readonly [string, string] | undefined
      for (const [tag, val] of [
        ["a", attK],
        ["i", item],
        ["t", thr]
      ] as const) {
        const ak = runAliasKey(tag, val)
        if (ak !== null && runIdx.has(ak)) {
          hit = runIdx.get(ak)
          break
        }
      }
      if (
        !hit &&
        ev !== "dead_run_reported" &&
        repo &&
        tnum !== null &&
        (att === undefined || att === null) &&
        (item === undefined || item === null) &&
        thr === null
      ) {
        const tk = `${repo}#${tnum}`
        const bucket = activeRuns.get(tk)
        if (bucket && bucket.size === 1) {
          hit = [tk, bucket.keys().next().value!]
        }
      }
      if (hit && ev !== "dead_run_reported") retireRun(hit[0], hit[1])

      let wtk: string | null = null
      if (hit) {
        wtk = hit[0].toLowerCase()
      } else if (repo && tnum !== null) {
        wtk = `${repo.toLowerCase()}#${tnum}`
      } else if (typeof attK === "string") {
        const m = REQ_TICKET_RE.exec(attK)
        if (m && m[1] && m[2]) wtk = `${m[1].toLowerCase()}#${Number.parseInt(m[2], 10)}`
      }
      if (
        wtk &&
        (recRaw.kind === undefined || recRaw.kind === null || recRaw.kind === "build") &&
        !(
          typeof attK === "string" &&
          (attK.startsWith("gate:") ||
            attK.startsWith("fix:") ||
            attK.startsWith("review:") ||
            attK.startsWith("prereview:") ||
            attK.startsWith("prereview-fix:") ||
            attK.startsWith("vote:") ||
            attK.startsWith("check:"))
        )
      ) {
        const outS = (asNonEmptyString(d.status) ?? asNonEmptyString(d.outcome) ?? "").toLowerCase()
        const isWasted =
          (ev === "attempt_ended" && (outS === "failed" || outS === "cut")) ||
          (ev === "run_reaped" &&
            d.category !== "superseded" &&
            d.reason !== "pr_merged" &&
            d.reason !== "ticket_closed" &&
            d.reason !== "newer_attempt" &&
            d.reason !== "head_moved") ||
          ev === "dead_run_reported"
        if (isWasted) {
          let s = wastedRuns.get(wtk)
          if (!s) {
            s = new Set()
            wastedRuns.set(wtk, s)
          }
          s.add(String(hit ? hit[1] : attK ?? thr ?? `${ev}:${idx}`).toLowerCase())
        }
      }
      if (ev === "thread_ended" && thr) {
        for (const [k, c] of Array.from(claimsActive.entries())) {
          if (c.thread === thr) claimsActive.delete(k)
        }
      }
    } else if (ev === "gate_verdict" && repo && pnum !== null) {
      const v = asNonEmptyString(d.verdict)
      if (v) prVerdict.set(`${repo}#${pnum}`, v)
    } else if ((ev === "pr_opened" || ev === "pr_head") && repo && pnum !== null) {
      const norm = normalizePr(
        { ...d, head: recRaw.head, ticket: tnum, state: "open" },
        { repo, prNum: pnum }
      )
      if (norm) putPr(prState, norm)
      knownRefs.set(`${repo}#${pnum}`, "open")
    } else if (ev === "pr_closed" && repo && pnum !== null) {
      const k = `${repo}#${pnum}`
      const prev = prState.get(k) ?? { repo, number: pnum, merged: false, partial: false }
      prState.set(k, { ...prev, state: "closed" })
      closedPrs.add(k)
      knownRefs.set(k, "closed")
    } else if ((ev === "merged" || ev === "merged_outside_lane") && repo && pnum !== null) {
      const norm = normalizePr(
        { ...d, ticket: tnum, state: "merged", merged: true, merged_at: d.merged_at ?? ts },
        { repo, prNum: pnum, forcedMerged: true }
      )
      if (norm) {
        const prRec = putPr(prState, norm)
        const vEff = asNonEmptyString(d.verdict) ?? prVerdict.get(`${repo}#${pnum}`)
        if (vEff === "FAIL" && repo === "shyamsivakumar/mac-ops" && tnum !== null) {
          prRec.loose_fail = true
          const rec = ensureTicket(tickets, repo, tnum, ["stage:todo"])
          rec.labels_known = true
          rec.loose_requeues = (rec.loose_requeues ?? 0) + 1
          const hasTodo = rec.labels.some(
            (l) => (isRecord(l) ? l.name : l) === "stage:todo"
          )
          if (!hasTodo) {
            rec.labels = [
              ...rec.labels.filter((l) => !String(l).startsWith("stage:")),
              "stage:todo"
            ]
          }
          clearRuns(`${repo}#${tnum}`)
        }
      }
      const pk = `${repo}#${pnum}`
      closedPrs.add(pk)
      knownRefs.set(pk, "merged")
      if (tnum !== null) dropClaims(repo, tnum)
    } else if (ev === "partial_merged" && repo && pnum !== null) {
      const pk = `${repo}#${pnum}`
      const prev = prState.get(pk) ?? { repo, number: pnum }
      prState.set(pk, {
        ...prev,
        repo,
        number: pnum,
        partial: true,
        merged: true,
        state: "merged",
        ...(tnum !== null ? { ticket: tnum } : {})
      })
      if (tnum !== null) clearRuns(`${repo}#${tnum}`)
    } else if (ev === "start_refused" && repo && tnum !== null) {
      const reason = String(d.reason)
      const evPass = asInt(d.pass) ?? asInt(d.first_pass)
      const k = `${repo}#${tnum}`
      let hist = refusalHist.get(k)
      if (hist && hist.reason === reason) {
        hist.count = (hist.count ?? 1) + 1
        hist.last_tick = tickCount
        if (evPass !== null) hist.last_pass = evPass
      } else {
        hist = {
          reason,
          count: 1,
          last_pass: evPass,
          last_tick: tickCount,
          parked: false
        }
        refusalHist.set(k, hist)
      }
      if (d.parked === true) {
        hist.parked = true
        hist.parked_reason = reason
      }
    } else if (ev === "ticket_parked" && repo && tnum !== null) {
      const reason = String(d.reason)
      const k = `${repo}#${tnum}`
      let hist = refusalHist.get(k)
      if (!hist) {
        hist = {
          reason,
          count: parkAfter,
          last_pass: asInt(d.pass),
          last_tick: tickCount,
          parked: true
        }
        refusalHist.set(k, hist)
      }
      hist.parked = true
      hist.parked_reason = reason
      hist.reason = reason
      const cv = asInt(d.consecutive)
      if (cv !== null) hist.count = Math.max(hist.count ?? 0, cv)
    }
  }

  let runIdxExt = -1
  for (const rv of iterVals(meta.runs) ?? []) {
    runIdxExt += 1
    if (!isRecord(rv)) continue
    const stL = String(rv.status ?? "running").toLowerCase()
    const okStatus =
      stL === "running" ||
      stL === "queued" ||
      stL === "active" ||
      stL === "starting" ||
      stL === "preparing" ||
      stL === "waiting"
    const rk = rv.kind
    const rr = asNonEmptyString(rv.repo)
    const rt = ticketInt(rv.ticket)
    if (
      okStatus &&
      rk !== "gate" &&
      rk !== "review" &&
      rk !== "fix" &&
      rk !== "prereview" &&
      rr &&
      rt !== null
    ) {
      registerRun(
        `${rr}#${rt}`,
        asNonEmptyString(rv.attempt) ?? `ext-run-${runIdxExt}`,
        asNum(rv.ts) ?? 0.0,
        asNonEmptyString(rv.attempt),
        rv.item,
        asNonEmptyString(rv.thread)
      )
    }
  }

  let explicitKeys: Set<string> | null = null
  const candSrc = Object.prototype.hasOwnProperty.call(meta, "tickets")
    ? meta.tickets
    : Object.prototype.hasOwnProperty.call(meta, "candidates")
      ? meta.candidates
      : meta.issues
  if (candSrc !== undefined && candSrc !== null) {
    explicitKeys = new Set<string>()
    const candIt = iterVals(candSrc)
    if (candIt !== null) {
      for (let i = 0; i < candIt.length; i += 1) {
        const k = mergeCandidate(tickets, candIt[i], i, unknown)
        if (k) explicitKeys.add(k)
      }
    } else {
      unknown.push({ index: -1, event: "candidates", reason: "bad_candidates" })
    }
  }

  for (const prKey of ["prs", "pulls", "open_prs", "merged_prs"] as const) {
    for (const rawP of iterVals(meta[prKey]) ?? []) {
      if (isRecord(rawP)) {
        const norm = normalizePr(rawP, { forcedMerged: prKey === "merged_prs" })
        if (norm) putPr(prState, norm)
      }
    }
  }

  let extClaimIdx = -1
  for (const c of iterVals(meta.claims) ?? []) {
    extClaimIdx += 1
    if (!isRecord(c)) continue
    const r = asNonEmptyString(c.repo)
    const tn = ticketInt(c.ticket)
    if (r && tn !== null && Array.isArray(c.files)) {
      const cf = narrowed(c.files.filter((f): f is string => typeof f === "string"))
      if (cf.length > 0) {
        claimsActive.set(asNonEmptyString(c.claim_id) ?? `ext-${extClaimIdx}`, {
          repo: r,
          ticket: tn,
          files: cf,
          thread: asNonEmptyString(c.thread),
          ts: asNum(c.ts) ?? 0.0,
          lease: asNum(c.lease),
          expires_at: asNum(c.expires_at)
        })
      }
    }
  }

  if (meta.ref_states instanceof Map) {
    for (const [rk, rv] of meta.ref_states.entries()) {
      if (Array.isArray(rk) && rk.length === 2 && typeof rk[0] === "string") {
        const rn = ticketInt(rk[1])
        if (rn !== null && typeof rv === "string") {
          knownRefs.set(`${rk[0]}#${rn}`, rv.toLowerCase())
        }
      }
    }
  } else if (isRecord(meta.ref_states)) {
    for (const [k, rv] of Object.entries(meta.ref_states)) {
      const parts = rsplit1(k, "#")
      if (parts.length === 2 && typeof rv === "string") {
        const rn = ticketInt(parts[1])
        if (rn !== null) knownRefs.set(`${parts[0]}#${rn}`, rv.toLowerCase())
      }
    }
  }

  const effNow = now !== null ? now : lastTs > 0 ? lastTs : null
  const liveClaims: Array<ClaimEntry> = []
  for (const c of claimsActive.values()) {
    if (closedTickets.has(`${c.repo}#${c.ticket}`)) continue
    if (effNow !== null) {
      if (typeof c.expires_at === "number" && c.expires_at <= effNow) continue
      if (c.expires_at === null && c.ts > 0) {
        const tr = tickets.get(`${c.repo}#${c.ticket}`)
        const tt = tr ? splitLabels(tr.labels ?? [])[0].type! : []
        const leaseLim =
          c.lease !== null
            ? c.lease
            : (leaseLimits.get(tt.length === 1 ? tt[0]! : "") ??
              leaseLimits.get("") ??
              DEFAULT_LEASE)
        if (c.ts + leaseLim <= effNow) continue
      }
    }
    liveClaims.push(c)
  }

  const pullsByTicket = new Map<string, Array<UnknownRecord>>()
  for (const p of prState.values()) {
    const tn = ticketInt(p.ticket)
    if (tn !== null) {
      const k = `${String(p.repo)}#${tn}`
      let arr = pullsByTicket.get(k)
      if (!arr) {
        arr = []
        pullsByTicket.set(k, arr)
      }
      arr.push(p)
    }
  }

  const hasLoad1 = Object.prototype.hasOwnProperty.call(meta, "load1")
  const rawL1 = hasLoad1 ? meta.load1 : meta.load
  const load1 = asNum(rawL1)
  const load5 = asNum(meta.load5)
  let maxPerPass = asInt(meta.max_starts_per_pass, 0)
  for (const [rawV, val, rsn] of [
    [rawL1, load1, "bad_load"],
    [meta.load5, load5, "bad_load5"],
    [meta.max_starts_per_pass, maxPerPass, "bad_max_starts_per_pass"]
  ] as const) {
    if (rawV !== undefined && rawV !== null && val === null) {
      return {
        start: [],
        refused: [],
        parked: [],
        events: [],
        unknown: [...unknown, { index: -1, event: null, reason: rsn }]
      }
    }
  }
  if (maxPerPass === null && (load1 !== null || load5 !== null)) {
    maxPerPass =
      (load1 !== null && load1 > 20) || (load5 !== null && load5 >= 28) ? 1 : 3
  }

  const maxBuildersMap = new Map<string, number>()
  const badCapRepos = new Set<string>()
  const mbFromRepos: UnknownRecord = {}
  for (const [r, v] of Object.entries(reposCfg)) {
    if (Object.prototype.hasOwnProperty.call(v, "maxBuilders")) mbFromRepos[r] = v.maxBuilders
  }
  const mbMeta = isRecord(meta.max_builders) ? meta.max_builders : {}
  for (const srcMb of [mbFromRepos, mbMeta]) {
    for (const [r, mb] of Object.entries(srcMb)) {
      const mv = asInt(mb, 0)
      if (mv === null) {
        unknown.push({ index: -1, event: "config", reason: "bad_max_builders" })
        badCapRepos.add(r)
      } else {
        maxBuildersMap.set(r, mv)
        badCapRepos.delete(r)
      }
    }
  }

  const killSwitch = Boolean(meta.kill_switch || meta.dispatch_stopped)
  const holdStarts = Boolean(meta.hold_starts)
  const frozen = Boolean(meta.frozen)
  const planTickets = new Set<number>()
  if (Array.isArray(meta.plan_tickets) || isSeq(meta.plan_tickets)) {
    for (const x of meta.plan_tickets as Iterable<unknown>) {
      if (typeof x === "number" && Number.isInteger(x)) planTickets.add(x)
    }
  }
  const lb = asInt(meta.live_builders, -Infinity)
  const liveBuilders =
    lb !== null
      ? lb
      : Array.isArray(meta.watch) || meta.watch instanceof Set
        ? Array.from(meta.watch as Iterable<unknown>).length
        : activeRuns.size
  const usedSlots = Object.prototype.hasOwnProperty.call(meta, "used_slots")
    ? asInt(meta.used_slots, 0)
    : (latestSlots.live ?? null)
  let slotCap: number | null = null
  for (const cv of [meta.slot_cap, meta.cap, latestSlots.cap]) {
    const v = asInt(cv, 0)
    if (v !== null) {
      slotCap = v
      break
    }
  }
  const buildSlots = asInt(meta.build_slots, 0)
  let buildCap: number | null = null
  for (const cv of [meta.build_cap, meta.build_limit]) {
    const v = asInt(cv, 0)
    if (v !== null) {
      buildCap = v
      break
    }
  }

  const starts: Array<StartCandidate> = []
  const refusals: Array<Refusal> = []
  const parkedActions: Array<ParkAction> = []
  const outEvents: Array<UnknownRecord> = []
  const passSeen: Array<[string, number, string]> = []
  const repoStarted = new Map<string, number>()
  const batchClaims: Array<ClaimEntry> = [...liveClaims]

  const refuse = (
    repo: string,
    num: number,
    reason: string,
    category: string,
    labeledParked = false
  ): void => {
    const k = `${repo}#${num}`
    const hist = refusalHist.get(k)
    if (labeledParked || (hist && hist.parked && hist.parked_reason === reason)) {
      refusals.push({
        repo,
        ticket: num,
        reason: `parked: ${(hist ? hist.parked_reason : null) || reason}`,
        category: "parked",
        log: false,
        consecutive: Math.max(parkAfter, hist ? hist.count : parkAfter),
        park: false
      })
      return
    }
    const cur = explicitPass !== null ? explicitPass : tickCount > 0 ? tickCount : null
    let cons: number
    let logNow: boolean
    if (hist && hist.reason === reason) {
      const prevP = explicitPass !== null ? hist.last_pass : (hist.last_tick ?? tickCount)
      if (cur === null) {
        cons = (hist.count ?? 1) + 1
        logNow = false
      } else if (prevP === cur) {
        cons = Math.max(1, hist.count ?? 1)
        logNow = false
      } else if (prevP === cur - 1) {
        cons = (hist.count ?? 1) + 1
        logNow = false
      } else {
        cons = 1
        logNow = true
      }
    } else {
      cons = 1
      logNow = true
    }
    const shouldPark = PARKABLE.has(category) && cons >= parkAfter
    refusals.push({
      repo,
      ticket: num,
      reason,
      category,
      log: logNow,
      consecutive: cons,
      park: shouldPark
    })
    const comment = `Parked by Harness: start refused ${cons} passes in a row (${reason}). Fix the ticket and remove \`${parkLabel}\` to retry.`
    if (shouldPark) {
      parkedActions.push({
        repo,
        ticket: num,
        reason,
        label: parkLabel,
        comment,
        consecutive: cons
      })
    }
    if (logNow) {
      outEvents.push({
        event: "start_refused",
        repo,
        ticket: num,
        data: {
          reason,
          category,
          consecutive: cons,
          parked: shouldPark,
          ...(explicitPass !== null ? { pass: explicitPass } : {})
        }
      })
    } else if (shouldPark) {
      outEvents.push({
        event: "ticket_parked",
        repo,
        ticket: num,
        data: {
          reason,
          category,
          label: parkLabel,
          comment,
          consecutive: cons
        }
      })
    } else if (
      PARKABLE.has(category) &&
      cur !== null &&
      !(hist && (explicitPass !== null ? hist.last_pass : hist.last_tick) === cur)
    ) {
      passSeen.push([repo, num, reason])
    }
  }

  const candidateKeys = Array.from(tickets.keys()).filter(
    (k) => explicitKeys === null || explicitKeys.has(k)
  )
  const sortItems = candidateKeys.map((k) => {
    const [repo, numStr] = rsplit1(k, "#") as [string, string]
    const num = Number.parseInt(numStr, 10)
    const rec = tickets.get(k)!
    let prio = 999
    if (typeof rec.priority_override === "number" && Number.isInteger(rec.priority_override)) {
      prio = rec.priority_override
    } else {
      const pLabels = splitLabels(rec.labels ?? [])[0].priority!
      for (const rp of pLabels) {
        const p = asciiPosInt(rp)
        if (p !== null && p < prio) prio = p
      }
    }
    return { repo, num, rec, prio }
  })
  sortItems.sort((a, b) => a.prio - b.prio || a.num - b.num || (a.repo < b.repo ? -1 : a.repo > b.repo ? 1 : 0))

  for (const { repo, num, rec } of sortItems) {
    if (rec.state !== "OPEN" && !rec.explicit) continue
    const [groups, hasParkLabel] = splitLabels(rec.labels ?? [])
    if (hasParkLabel) {
      refuse(
        repo,
        num,
        refusalHist.get(`${repo}#${num}`)?.parked_reason || "labeled stage:parked",
        "parked",
        true
      )
      continue
    }

    const comments = rec.comments ?? []
    const tPulls = [
      ...(pullsByTicket.get(`${repo}#${num}`) ?? []),
      ...(rec.pulls ?? [])
    ]
    const openPrsT = tPulls.filter((p) => p.state === "open")
    if (openPrsT.length > 0) {
      let bestPr = openPrsT[0]!
      let bestC = parseIso(bestPr.createdAt) ?? 0.0
      let bestN = ticketInt(bestPr.number) ?? 0
      for (const p of openPrsT.slice(1)) {
        const c = parseIso(p.createdAt) ?? 0.0
        const n = ticketInt(p.number) ?? 0
        if (c > bestC || (c === bestC && n > bestN)) {
          bestPr = p
          bestC = c
          bestN = n
        }
      }
      refuse(repo, num, `open pull request #${String(bestPr.number)} already references this issue`, "open_pr")
      continue
    }

    const rTs = restartTs(comments)
    const closedVia = new Set<number>()
    for (const c of comments) {
      if (isRecord(c)) {
        for (const m of String(c.body ?? "").matchAll(CLOSE_PASS_RE)) {
          closedVia.add(Number.parseInt(m[1]!, 10))
        }
      }
    }
    const blockingMerged = tPulls.filter((p) => {
      if (!p.merged || p.partial) return false
      const mAt = parseIso(p.mergedAt)
      if (rTs !== null && mAt !== null && mAt <= rTs) return false
      if (p.loose_fail && (rec.loose_requeues ?? 0) <= MAX_LOOSE_REQUEUES) return false
      const pFiles = p.files
      if (
        Array.isArray(pFiles) &&
        pFiles.length > 0 &&
        !pFiles.some((f) => typeof f === "string" && delivers(f)) &&
        !closedVia.has(ticketInt(p.number) ?? -1)
      ) {
        return false
      }
      return true
    })
    if (blockingMerged.length > 0) {
      let bestPr = blockingMerged[0]!
      let bestM = parseIso(bestPr.mergedAt) ?? 0.0
      let bestN = ticketInt(bestPr.number) ?? 0
      for (const p of blockingMerged.slice(1)) {
        const m = parseIso(p.mergedAt) ?? 0.0
        const n = ticketInt(p.number) ?? 0
        if (m > bestM || (m === bestM && n > bestN)) {
          bestPr = p
          bestM = m
          bestN = n
        }
      }
      refuse(repo, num, `already merged via #${String(bestPr.number)}; close the issue`, "already_merged")
      continue
    }

    if (groups.hold!.length > 0) {
      refuse(repo, num, `on hold (${HOLD_LABEL}); only Shyam clears it`, "hold")
      continue
    }
    if (rec.state !== "OPEN") {
      refuse(repo, num, `issue is ${String(rec.state ?? "closed").toLowerCase()}`, "closed")
      continue
    }

    let rcfg: UnknownRecord | undefined = reposCfg[repo]
    if (!rcfg && meta.strict_repos) {
      refuse(repo, num, `repo ${repo} is not configured`, "repo_unconfigured")
      continue
    }
    rcfg = rcfg ?? {}
    if (Object.prototype.hasOwnProperty.call(rcfg, "key") && rcfg.key === null) {
      refuse(repo, num, `repo ${repo} has no key configured`, "key")
      continue
    }
    const title = asNonEmptyString(rec.title)
    const rkey = asNonEmptyString(rcfg.key)
    if (title && rkey) {
      const km = TITLE_KEY_RE.exec(title)
      if (!km) {
        refuse(repo, num, "missing key in title", "key")
        continue
      }
      if (km[1] !== rkey) {
        refuse(repo, num, `key prefix ${km[1]} does not match repo key ${rkey}`, "key")
        continue
      }
      rec.key = km[0]
    }

    const gt = groups.type!
    const gs = groups.stage!
    const gp = groups.priority!
    const gb = groups.builder!
    const gr = groups.reviewer!

    let lblErr: readonly [string, string] | null = null
    if (gt.length === 0) lblErr = ["missing type label", "type_label"]
    else if (gt.length !== 1) lblErr = [`needs exactly one type label, found ${gt.length}`, "type_label"]
    else if (!validTypes.has(gt[0]!)) lblErr = [`unknown type label ${gt[0]}`, "type_label"]
    else if (gs.length !== 1) lblErr = [`needs exactly one stage label, found ${gs.length}`, "stage_label"]
    else if (!validStages.has(gs[0]!)) lblErr = [`unknown stage label ${gs[0]}`, "stage_label"]
    else {
      for (const f of ["priority", "builder", "reviewer"] as const) {
        if (groups[f]!.length > 1) {
          lblErr = [`more than one ${f} label: ${groups[f]!.join(", ")}`, "label"]
          break
        }
      }
      if (!lblErr) {
        if (gp.length > 0 && !validPrios.has(gp[0]!)) lblErr = [`unknown priority label ${gp[0]}`, "label"]
        else if (validBuilders !== null && gb.length > 0 && !validBuilders.has(gb[0]!)) {
          lblErr = [`unknown builder alias ${gb[0]}`, "label"]
        } else if (validReviewers !== null && gr.length > 0 && !validReviewers.has(gr[0]!)) {
          lblErr = [`unknown reviewer alias ${gr[0]}`, "label"]
        }
      }
    }
    if (lblErr) {
      refuse(repo, num, lblErr[0], lblErr[1])
      continue
    }

    if (typeof rec.body === "string") {
      const tsStatus = templateStatus(rec.body, templateSecs, openOnlySecs)
      const badSecs = Object.entries(tsStatus).filter(([, v]) => v !== "ok")
      if (badSecs.length > 0) {
        refuse(
          repo,
          num,
          "template sections " + badSecs.map(([s, v]) => `${s} (${v})`).join(", "),
          "template"
        )
        continue
      }
    } else if (rec.template_ok !== true) {
      refuse(repo, num, "template incomplete", "template")
      continue
    }

    const [bReason, bCat, stack] = checkBlockers(
      repo,
      num,
      rec,
      rcfg,
      closedTickets,
      closedPrs,
      knownRefs,
      keyMap,
      pullsByTicket
    )
    if (bReason && bCat) {
      refuse(repo, num, bReason, bCat)
      continue
    }
    if (corruptRepos.has("*") || corruptRepos.has(repo)) {
      refuse(repo, num, "claim or run state unreadable", "unreadable_state")
      continue
    }

    const tkKey = `${repo}#${num}`
    const runsT = activeRuns.get(tkKey)
    if (runsT) {
      const hasLive = Array.from(runsT.values()).some(
        (r) =>
          effNow === null ||
          r.ts <= 0 ||
          effNow - r.ts < SIDE_EFFECT_WINDOW ||
          Boolean(r.att)
      )
      if (hasLive) {
        const firstAtt =
          Array.from(runsT.values()).find((r) => Boolean(r.att))?.att ?? "in flight"
        refuse(repo, num, `already active (${firstAtt})`, "active")
        continue
      }
    }

    const wc = wastedRuns.get(`${repo.toLowerCase()}#${num}`)?.size ?? 0
    if (
      !rec.fresh &&
      tPulls.length === 0 &&
      ((meta.enforce_attempt_cap && rec.attempts >= MAX_ATTEMPTS_WITHOUT_PR) ||
        wc >= MAX_ATTEMPTS_WITHOUT_PR)
    ) {
      refuse(
        repo,
        num,
        wc >= MAX_ATTEMPTS_WITHOUT_PR
          ? `${wc} wasted runs ended without a pull request`
          : `${rec.attempts} attempts ended without a pull request`,
        "attempts_cap"
      )
      continue
    }

    let scope: ReadonlyArray<string>
    if (rec.scope && rec.scope.length > 0) {
      scope = narrowed(rec.scope)
    } else if (typeof rec.body === "string") {
      if (extractScopeEntries(rec.body).length === 0) {
        refuse(repo, num, "scope_missing", "scope_missing")
        continue
      }
      scope = narrowed(extractScope(rec.body))
    } else {
      scope = []
    }

    let ovHit: readonly [number, string] | null = null
    for (const c of batchClaims) {
      if (c.repo === repo && c.ticket !== num) {
        for (const sf of scope) {
          for (const cf of c.files) {
            if (overlaps(sf, cf)) {
              ovHit = [c.ticket, sf]
              break
            }
          }
          if (ovHit) break
        }
      }
      if (ovHit) break
    }
    if (ovHit) {
      refuse(repo, num, `overlaps #${ovHit[0]} on ${ovHit[1]}`, "claim_overlap")
      continue
    }

    const ownHot = new Set<string>()
    if (Array.isArray(rcfg.hotFiles)) {
      for (const hp of rcfg.hotFiles) {
        if (typeof hp !== "string") continue
        const h = hp.startsWith("./") ? hp.slice(2) : hp
        if (
          scope.some((sf) => {
            const sfc = sf.startsWith("./") ? sf.slice(2) : sf
            return h === sfc || (sf.endsWith("/") && h.startsWith(sf))
          })
        ) {
          ownHot.add(h)
        }
      }
    }
    if (ownHot.size > 0) {
      let hh: readonly [string, number] | null = null
      for (const p of prState.values()) {
        if (p.repo === repo && p.state === "open" && p.ticket !== num && Array.isArray(p.files)) {
          for (const pf of p.files) {
            if (typeof pf === "string") {
              const pfc = pf.startsWith("./") ? pf.slice(2) : pf
              if (ownHot.has(pfc)) {
                hh = [pfc, Number(p.number)]
                break
              }
            }
          }
        }
        if (hh) break
      }
      if (hh) {
        refuse(repo, num, `hot file ${hh[0]} is changed by open PR #${hh[1]}`, "hot_file")
        continue
      }
    }

    const mb = maxBuildersMap.get(repo)
    let repoActive = 0
    for (const k of activeRuns.keys()) {
      if (rsplit1(k, "#")[0] === repo) repoActive += 1
    }
    const ra = repoActive + (repoStarted.get(repo) ?? 0)
    const ns = starts.length

    let capErr: readonly [string, string] | null = null
    if (frozen && !planTickets.has(num)) {
      capErr = ["frozen (non-plan ticket)", "frozen"]
    } else if (badCapRepos.has(repo)) {
      capErr = [`${repo} maxBuilders config invalid`, "unreadable_state"]
    } else if (mb === 0) {
      capErr = [`${repo} builders are paused (maxBuilders=0)`, "paused"]
    } else if (killSwitch) {
      capErr = ["dispatch stopped or kill switch on", "load"]
    } else if (holdStarts) {
      capErr = ["starts held", "load"]
    } else if (load5 !== null && load5 >= 40) {
      capErr = [`load5 ${load5.toFixed(1)} >= 40`, "load"]
    } else if (load1 !== null && load1 > 20 && liveBuilders + ns >= 6) {
      capErr = [`load ${load1.toFixed(1)} > 20 with ${liveBuilders + ns} live builders`, "load"]
    } else if (maxPerPass !== null && ns >= maxPerPass) {
      capErr = [`per-pass start cap reached (${maxPerPass})`, "load"]
    } else if (slotCap !== null && usedSlots !== null && usedSlots + ns >= slotCap) {
      capErr = [`slots full (${usedSlots + ns}/${slotCap})`, "load"]
    } else if (buildCap !== null && buildSlots !== null && buildSlots + ns >= buildCap) {
      capErr = [`build slots full (${buildSlots + ns}/${buildCap})`, "load"]
    } else if (mb !== undefined && mb > 0 && ra >= mb) {
      capErr = [`${repo} maxBuilders=${mb} reached (${ra})`, "load"]
    }
    if (capErr) {
      refuse(repo, num, capErr[0], capErr[1])
      continue
    }

    const prioOut =
      typeof rec.priority_override === "number" && Number.isInteger(rec.priority_override)
        ? rec.priority_override
        : gp.length > 0
          ? asciiPosInt(gp[0]!)
          : null

    starts.push({
      repo,
      ticket: num,
      key: asNonEmptyString(rec.key),
      attempt: (rec.attempts ?? 0) + 1,
      priority: prioOut,
      ticket_type: gt[0]!,
      scope,
      stacked_on: stack ? stack[1] : null,
      stack_ref: stack ? stack[0] : null
    })
    repoStarted.set(repo, (repoStarted.get(repo) ?? 0) + 1)
    if (scope.length > 0) {
      batchClaims.push({
        repo,
        ticket: num,
        files: scope,
        thread: null,
        ts: 0,
        lease: null,
        expires_at: null
      })
    }
  }

  if (passSeen.length > 0) {
    outEvents.push({
      event: "start_pass",
      data: {
        checkpoint: true,
        seen: passSeen,
        ...(explicitPass !== null ? { pass: explicitPass } : { tick: tickCount })
      }
    })
  }

  return {
    start: starts,
    refused: refusals,
    parked: parkedActions,
    events: outEvents,
    unknown
  }
}

export const readyEffect = (state: unknown): Effect.Effect<Ready> =>
  Effect.sync(() => ready(state))
