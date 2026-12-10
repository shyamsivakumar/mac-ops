import { Effect } from "effect"
import { asFinite, asInt, asNonEmptyString, cmpStr, hasOwn, isRecord, isSeq, KNOWN_EVENTS, lastPart, partition1, posixNormpath, rsplit1, SHA_RE, splitLines, type UnknownRecord } from "./util"

export const DEFAULT_LEASE = 720.0, SIDE_EFFECT_WINDOW = 600.0, DEFAULT_PARK_AFTER = 3, MAX_LOOSE_REQUEUES = 3, MAX_ATTEMPTS_WITHOUT_PR = 3
export const HOLD_LABEL = "stage:hold", PARK_LABEL = "stage:parked"
export const DEFAULT_TEMPLATE: ReadonlyArray<string> = ["Goal and why", "Context", "Scope and non-goals", "Design fit", "Blocked by", "Acceptance and proof", "Empirical proof", "CI", "Must not cause", "Data/secrets and stop conditions", "Failure behavior", "Rollback", "Gate", "Finish"]
export const DEFAULT_OPEN_ONLY: ReadonlySet<string> = new Set(["Failure behavior", "Empirical proof", "Standing instruction"])
export const VALID_STAGES: ReadonlySet<string> = new Set(["backlog", "todo"]), VALID_PRIORITIES: ReadonlySet<string> = new Set(["1", "2", "3", "4"])
export const VALID_TYPES: ReadonlySet<string> = new Set(["standard", "risky", "design", "large", "ui", "research", "rca", "chore"])
export const LEGACY_BUILDERS: Readonly<Record<string, string>> = { deepseek: "neon", kimi: "neon", router: "neon" }
export const DEFAULT_REPOS: Readonly<Record<string, UnknownRecord>> = {
  "shyamsivakumar/mac-ops": { key: "MO", hotFiles: ["coordinator/core-ts/src/tick.ts", "coordinator/core-ts/src/ticket.ts", "coordinator/v2/tick.py"] }, "digitized/Concerning": { key: "NING" },
  "shyamsivakumar/strategy-replay-workbench": { key: "SRW" }, "shyamsivakumar/scrapers": { key: "SCR" }, "shyamsivakumar/sams-llm-wiki": { key: "LMW" }, "shyamsivakumar/fantasy-football-toolkit": { key: "FFBT" },
  "shyamsivakumar/scripture-scroll": { key: "STS", maxBuilders: 0 }, "shyamsivakumar/CineJar": { key: "JAR", maxBuilders: 0 }, "shyamsivakumar/openscan": { key: "OPN", maxBuilders: 0 },
  "shyamsivakumar/recoup": { key: "RCP", maxBuilders: 0 }, "shyamsivakumar/catalouge": { key: "CTL", maxBuilders: 0 }, "shyamsivakumar/tunerise": { key: "TNR", maxBuilders: 0 }
}

const HEADING_RE = /^(#{1,6})\s+(.*?)\s*#*\s*$/, TITLE_KEY_RE = /^([A-Za-z][A-Za-z0-9]*)-([0-9]+)\b/, LABEL_LINE_RE = /^\s*(?:\*\*)?\s*([0-9A-Za-z][^:]*?)\s*(?:\*\*)?\s*:\s*(?:\*\*)?(.*)$/
const FENCED_RE = /```.*?```/gs, DETAILS_RE = /<details\b.*?<\/details>/gis, COMMENT_RE = /<!--.*?-->/gs
const REPO_REF_RE = /\b([A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+)#([0-9]+)\b/g, BARE_REF_RE = /(?<![\w/#])#([0-9]+)\b/g
const RESTART_RE = /\b(restart|redo|again|reopen|rework|retry|fix|start over|another pass|not done|incomplete)\b/i
const CLOSE_PASS_RE = /VERDICT: PASS\.\s*Merged via #([0-9]+)\b/g, PARTIAL_YES_RE = /^[ \t]*Partial:[ \t]*yes\b/im
const BRANCH_RE = /^[A-Za-z0-9_][A-Za-z0-9._/-]*$/, REQ_TICKET_RE = /^ticket:([^/\s#]+\/[^/\s#]+)#([0-9]+):a([0-9]+)$/
const ISSUE_URL_RE = /^https?:\/\/[^/]+\/([^/\s#]+\/[^/\s#]+)\/issues\/[0-9]+/, ISO_Z_RE = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})(?:\.(\d{1,6}))?Z$/
const PARKABLE = new Set(["type_label", "stage_label", "label", "key", "template", "scope_missing", "already_merged", "approval_required", "attempts_cap", "repo_unconfigured"])
const CRITICAL_STATE_EVS = new Set(["claim", "claim_released", "ticket_started", "attempt_started", "launched"])
const PROSE_SLASH_WORDS = new Set(["and/or", "or/and", "yes/no", "true/false", "pass/fail", "read/write", "input/output", "on/off", "in/out"])
const SCOPE_EXT_RE = /[^/\\]\.[A-Za-z][A-Za-z0-9]{0,9}$/, SCOPE_BAD_CHARS_RE = /[\s()\[\]{}'\"?!;<>]/, SCOPE_BARE_SPLIT_RE = /\s*(?::\s+|—\s+|-\s+)/

export interface StartCandidate { readonly repo: string; readonly ticket: number; readonly key: string | null; readonly attempt: number; readonly priority: number | null; readonly ticket_type: string | null; readonly scope: ReadonlyArray<string>; readonly stacked_on: string | null; readonly stack_ref: string | null }
export interface Refusal { readonly repo: string; readonly ticket: number; readonly reason: string; readonly category: string; readonly log: boolean; readonly consecutive: number; readonly park: boolean }
export interface ParkAction { readonly repo: string; readonly ticket: number; readonly reason: string; readonly label: string; readonly comment: string; readonly consecutive: number }
export interface Ready { readonly start: ReadonlyArray<StartCandidate>; readonly refused: ReadonlyArray<Refusal>; readonly parked: ReadonlyArray<ParkAction>; readonly events: ReadonlyArray<UnknownRecord>; readonly unknown: ReadonlyArray<UnknownRecord> }

const asciiPosInt = (s: string): number | null => { if (!/^[0-9]+$/.test(s)) return null; const n = Number.parseInt(s, 10); return n > 0 ? n : null }
const ticketInt = (v: unknown): number | null => typeof v === "number" ? asInt(v) : typeof v === "string" ? asciiPosInt(v) : null
const canon = (text: string): string => text.toLowerCase().split(/[\s/,]+/).filter((w) => w && w !== "and").join(" ")
const iterVals = (raw: unknown): Array<unknown> | null => isRecord(raw) ? Object.values(raw) : raw instanceof Map ? Array.from(raw.values()) : (Array.isArray(raw) || isSeq(raw)) ? Array.from(raw as Iterable<unknown>) : null
const escapeRegex = (s: string): string => s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")

function parseIso(v: unknown): number | null {
  if (typeof v === "number") return asFinite(v)
  if (typeof v !== "string" || !v.trim().endsWith("Z")) return null
  const m = ISO_Z_RE.exec(v.trim()); if (!m) return null
  const [y, mo, d, h, mi, se] = m.slice(1, 7).map((x) => Number.parseInt(x!, 10)) as [number, number, number, number, number, number]
  if (mo < 1 || mo > 12 || d < 1 || d > 31 || h > 23 || mi > 59 || se > 59) return null
  const dt = new Date(Date.UTC(y, mo - 1, d, h, mi, se, 0))
  return dt.getUTCFullYear() === y && dt.getUTCMonth() === mo - 1 && dt.getUTCDate() === d ? dt.getTime() / 1000 + (m[7] ? Number.parseFloat(`0.${m[7]}`) : 0) : null
}
function delivers(p: string): boolean {
  const low = p.toLowerCase(), leaf = lastPart(low, "/")
  if (low.startsWith(".agents/") || low.startsWith("coordinator/config/") || low.startsWith("runtime/") || leaf === "agents.md" || leaf === "claude.md" || leaf === "skill.md") return true
  return !(low.startsWith("evidence/") || low.startsWith("docs/") || low.endsWith(".md"))
}
function restartTs(comments: Iterable<unknown>): number | null {
  let maxTs: number | null = null
  for (const c of comments) {
    if (!isRecord(c)) continue
    const txt = String(c.body ?? "").trim()
    if (txt.toLowerCase().startsWith("coordinator") && RESTART_RE.test(txt)) { const ts = parseIso(c.createdAt ?? c.created_at ?? c.ts); if (ts !== null && (maxTs === null || ts > maxTs)) maxTs = ts }
  }
  return maxTs
}
function strSet(raw: unknown, def: Set<string> | null, name: string, unknown: Array<UnknownRecord>): Set<string> | null {
  if (raw == null) return def
  const vals = Array.isArray(raw) || isSeq(raw) ? Array.from(raw as Iterable<unknown>) : null
  if (vals?.every((x) => typeof x === "string" && x.length > 0)) return new Set(vals as Array<string>)
  unknown.push({ index: -1, event: "config", reason: `bad_${name}` }); return def
}
function normalizePr(raw: UnknownRecord, opts?: { repo?: string | null; prNum?: number | null; forcedMerged?: boolean }): UnknownRecord | null {
  const r = opts?.repo ?? asNonEmptyString(raw.repo), pn = opts?.prNum ?? ticketInt(hasOwn(raw, "number") ? raw.number : raw.pr)
  if (!r || pn === null) return null
  const st = String(raw.state ?? "open").trim().toLowerCase(), merged = Boolean(opts?.forcedMerged || raw.merged || st === "merged"), body = typeof raw.body === "string" ? raw.body : null
  const out: UnknownRecord = { repo: r, number: pn, state: merged ? "merged" : st === "open" ? "open" : "closed", merged, partial: Boolean(raw.partial || (body && PARTIAL_YES_RE.test(body))) }
  for (const k of ["head", "branch", "base", "draft", "loose_fail"] as const) if (hasOwn(raw, k)) out[k] = raw[k]
  if (body !== null) out.body = body; if (ticketInt(raw.ticket) !== null) out.ticket = ticketInt(raw.ticket)
  if (Array.isArray(raw.files)) out.files = raw.files.filter((x): x is string => typeof x === "string")
  for (const [ak, sk] of [["mergedAt", "merged_at"], ["createdAt", "created_at"]] as const) if (hasOwn(raw, ak) || hasOwn(raw, sk)) out[ak] = parseIso(raw[ak] ?? raw[sk])
  return out
}
function putPr(prState: Map<string, UnknownRecord>, norm: UnknownRecord): UnknownRecord {
  const k = `${String(norm.repo)}#${String(norm.number)}`, prev = prState.get(k) ?? {}, next: UnknownRecord = { ...prev, ...norm, partial: Boolean(prev.partial || norm.partial) }
  prState.set(k, next); return next
}

type SectionMarker = readonly [number, string, number, string]
function sectionMarkers(lines: ReadonlyArray<string>, names: ReadonlyMap<string, string>): Array<SectionMarker> {
  const out: Array<SectionMarker> = []
  lines.forEach((line, i) => {
    const mh = HEADING_RE.exec(line)
    if (mh?.[1] && mh[2] !== undefined) { const hit = names.get(canon(mh[2].trim().replace(/^\*+|\*+$/g, "").trim().replace(/:+$/, "").trim())); if (hit !== undefined) out.push([i, hit, mh[1].length, ""]) }
    else if (!mh) { const ml = LABEL_LINE_RE.exec(line); if (ml?.[1] !== undefined && ml[2] !== undefined) { const hit = names.get(canon(ml[1])); if (hit !== undefined) out.push([i, hit, 0, ml[2]]) } }
  })
  return out
}
function sectionText(lines: ReadonlyArray<string>, markers: ReadonlyArray<SectionMarker>, found: SectionMarker, stopUnindented = false): string {
  const [si, , lvl, rest] = found; let nxt = lines.length
  for (const m of markers) if (m[0] > si && m[0] < nxt) nxt = m[0]
  if (lvl || !stopUnindented) {
    let end = nxt
    if (lvl) for (let j = si + 1; j < nxt; j += 1) { const h = HEADING_RE.exec(lines[j]!); if (h?.[1] && h[1].length <= lvl) { end = j; break } }
    return [rest, ...lines.slice(si + 1, end)].join("\n").replace(COMMENT_RE, "").trim()
  }
  const body: Array<string> = [rest], pend: Array<string> = []
  for (const ln of lines.slice(si + 1, nxt)) {
    const t = ln.trim(); if (!t) pend.push(ln); else if (/^\s/.test(ln[0] ?? "") || t[0] === "-" || t[0] === "*" || t[0] === "+") { body.push(...pend, ln); pend.length = 0 } else break
  }
  return body.join("\n").replace(COMMENT_RE, "").trim()
}
export function templateStatus(body: string, template: Iterable<string> = DEFAULT_TEMPLATE, openOnly: Iterable<string> = DEFAULT_OPEN_ONLY): Record<string, string> {
  const openSet = new Set(openOnly), lines = splitLines(body), tmpl = Array.from(template), nameMap = new Map<string, string>()
  for (let i = tmpl.length - 1; i >= 0; i -= 1) nameMap.set(canon(tmpl[i]!), tmpl[i]!)
  const markers = sectionMarkers(lines, nameMap), out: Record<string, string> = {}
  for (const s of tmpl) if (!openSet.has(s)) { const f = markers.find((m) => m[1] === s); out[s] = !f ? "missing" : sectionText(lines, markers, f) ? "ok" : "empty" }
  return out
}
function splitLabels(rawLabels: Iterable<unknown>): readonly [Record<string, Array<string>>, boolean] {
  const groups: Record<string, Array<string>> = { stage: [], hold: [], priority: [], type: [], builder: [], reviewer: [] }; let parked = false
  for (const item of rawLabels) {
    const s = typeof (isRecord(item) ? item.name : item) === "string" ? String(isRecord(item) ? item.name : item).trim() : ""; if (!s) continue
    if (s.toLowerCase() === HOLD_LABEL) groups.hold!.push("hold"); else if (s.toLowerCase() === PARK_LABEL) parked = true
    else { const [p, sep, v] = partition1(s, ":"); if (sep && p in groups && v) groups[p]!.push(v) }
  }
  return [groups, parked]
}
function cleanScopeToken(raw: string): string | null {
  const t = raw.trim().replace(/^\.\//, ""); if (!t || t.startsWith("-") || t.startsWith("/") || t.includes("://") || SCOPE_BAD_CHARS_RE.test(t)) return null
  const [base] = partition1(t, "::"); if (!base || base.split("/").includes("..") || PROSE_SLASH_WORDS.has(base.toLowerCase())) return null
  if (base.includes("/")) { const segs = base.split("/").filter(Boolean); return segs.length > 0 && !segs.some((s) => s === "." || s === "..") ? t : null }
  return SCOPE_EXT_RE.test(base) ? t : null
}
const IN_HEADER_RE = /^(?:\*\*)?In(?:\*\*)?\s*(?::|$)/, IN_PREFIX_RE = /^(?:\*\*)?In(?:\*\*)?\s*:?\s*/, IN_STOP_RE = /^(?:\*\*)?(?:Out|Size|Non-goals)(?:\*\*)?\s*:|^#/, BULLET_RE = /^(?:[-*+]|\d+[.)])\s+(.*)$/
export function extractScopeEntries(body: string): ReadonlyArray<string> {
  const lines = splitLines(body.replace(DETAILS_RE, "").replace(COMMENT_RE, ""))
  const markers = sectionMarkers(lines, new Map([[canon("Scope and non-goals"), "Scope"], [canon("Scope"), "Scope"]]))
  const m = markers.find((x) => x[1] === "Scope"), secLines = m ? splitLines(sectionText(lines, markers, m)) : lines, inIdx = secLines.findIndex((ln) => IN_HEADER_RE.test(ln.trim()))
  let inLines: Array<string> = []
  if (inIdx !== -1) { const first = secLines[inIdx]!.trim().replace(IN_PREFIX_RE, ""); inLines = first ? [first] : []; for (const ln of secLines.slice(inIdx + 1)) { if (IN_STOP_RE.test(ln.trim())) break; inLines.push(ln) } }
  else if (m) { for (const ln of secLines) { if (IN_STOP_RE.test(ln.trim())) break; inLines.push(ln) } } else return []
  const found: Array<string> = []
  for (const rawLn of inLines) {
    const s = rawLn.trim(), lowDot = s.toLowerCase().replace(/[.:]+$/, ""); if (!s || ["none", "n/a", "nil", "-"].includes(lowDot)) continue
    const mBul = BULLET_RE.exec(s), entry = mBul?.[1] !== undefined ? mBul[1].trim() : s
    if (entry.includes("`")) { for (const tm of (entry.startsWith("`") ? partition1(entry, ": ")[0] : entry).matchAll(/`([^`\s]+)`/g)) { const c = cleanScopeToken(tm[1]!); if (c) found.push(c) } }
    else { const parts = entry.split(SCOPE_BARE_SPLIT_RE)[0]!.trim().split(",").map((p) => p.trim()).filter(Boolean); if (parts.length > 0 && parts.every((p) => cleanScopeToken(p) !== null)) for (const p of parts) { const c = cleanScopeToken(p); if (c) found.push(c) } }
  }
  return Array.from(new Set(found))
}
export const extractScope = (body: string): ReadonlyArray<string> =>
  extractScopeEntries(body).filter((t) => !(t.startsWith("evidence/") || t.startsWith("docs/") || t.endsWith(".md") || t.split("/").includes("fixtures") || lastPart(t, "/").includes("proof")))

function parseClaim(raw: string): readonly [string, ReadonlySet<string>] | null {
  if (typeof raw !== "string" || !raw.trim()) return null
  const [pathPart, sep, fnPart] = partition1(raw.trim(), "::"); if (pathPart.startsWith("/") || pathPart.split("/").includes("..")) return null
  const norm = posixNormpath(pathPart); if (norm === "." || norm === ".." || norm.startsWith("../")) return null
  return [pathPart.endsWith("/") && !norm.endsWith("/") ? `${norm}/` : norm, sep ? new Set(fnPart.split(",").map((f) => f.trim()).filter(Boolean)) : new Set()]
}
function narrowed(entries: Iterable<string>): ReadonlyArray<string> {
  const parsed = Array.from(entries, (e) => [e, parseClaim(e)] as const), narrow = new Set(parsed.filter(([, p]) => p && p[1].size > 0).map(([, p]) => p![0]))
  return Array.from(new Set(parsed.filter(([, p]) => !(p && p[1].size === 0 && narrow.has(p[0]))).map(([r]) => r)))
}
function overlaps(a: string, b: string): boolean {
  const pa = parseClaim(a), pb = parseClaim(b); if (!pa || !pb) return false
  const [xa, fa] = pa, [xb, fb] = pb
  if (xa === xb) return fa.size === 0 || fb.size === 0 || Array.from(fa).some((f) => fb.has(f))
  return (xa.endsWith("/") && xb.startsWith(xa)) || (xb.endsWith("/") && xa.startsWith(xb))
}
function approvalReason(body: string, comments: Iterable<unknown>): string | null {
  const hits = body.replace(FENCED_RE, " ").replace(/^\s*#{1,6}\s+.*$/gm, " ").split(/(?<=[.!?])\s+|\n\s*\n/).map((p) => p.trim().split(/\s+/).join(" ")).filter(Boolean)
    .filter((s) => { const l = s.toLowerCase(); return (l.includes("only after") || l.includes("build only after") || l.includes("before building")) && (l.includes("review") || l.includes("approval") || l.includes("verdict")) })
  if (hits.length === 0) return null
  for (const c of comments) if (isRecord(c) && String(c.body ?? "").includes("VERDICT: PASS")) return null
  return `the body requires an approval before building: "${hits[0]}"`
}
function shapeError(raw: unknown): readonly [string | null, UnknownRecord, string | null] {
  if (!isRecord(raw)) return [null, {}, "not_a_mapping"]
  const ev = asNonEmptyString(raw.event); if (!ev) return [null, {}, "missing_event"]
  if (raw.data != null && !isRecord(raw.data)) return [ev, {}, "bad_data"]
  if (!KNOWN_EVENTS.has(ev)) return [ev, {}, "unknown_event"]
  for (const f of ["ticket", "pr"] as const) { const v = raw[f]; if (v != null && ((typeof v !== "number" && typeof v !== "string") || (typeof v === "number" && !Number.isInteger(v)) || (typeof v === "string" && asciiPosInt(v) === null))) return [ev, {}, `bad_${f}`] }
  if (raw.item != null && typeof raw.item !== "string" && !(typeof raw.item === "number" && Number.isInteger(raw.item))) return [ev, {}, "bad_item"]
  const d: UnknownRecord = isRecord(raw.data) ? raw.data : {}, repo = asNonEmptyString(raw.repo), tnum = ticketInt(raw.ticket), pnum = ticketInt(raw.pr)
  if (ev === "claim") {
    const act = d.action; if (!["acquire", "handover", "stuck", "release"].includes(String(act))) return [ev, d, "bad_claim_action"]
    if (!asNonEmptyString(d.claim_id)) return [ev, d, "bad_claim_id"]
    if (act !== "release") { if (!repo || tnum === null) return [ev, d, "bad_claim_target"]; if ((hasOwn(d, "files") && (!Array.isArray(d.files) || !d.files.every((f) => typeof f === "string"))) || (act === "acquire" && !hasOwn(d, "files"))) return [ev, d, "bad_claim_files"] }
  } else if (ev === "claim_released" && !asNonEmptyString(d.claim_id) && !(repo && tnum !== null)) return [ev, d, "bad_claim_released"]
  else if ((["ticket_opened", "ticket_started", "ticket_closed"].includes(ev) && (!repo || tnum === null)) || (["merged", "partial_merged", "merged_outside_lane"].includes(ev) && (!repo || pnum === null))) return [ev, d, `bad_${ev}_target`]
  else if ((ev === "start_refused" || ev === "ticket_parked") && (!repo || tnum === null || !asNonEmptyString(d.reason))) return [ev, d, `bad_${ev}`]
  return [ev, d, null]
}
function extractInputs(state: unknown): readonly [Iterable<unknown>, UnknownRecord, Array<UnknownRecord>] {
  if (isRecord(state)) {
    const evs = hasOwn(state, "events") ? state.events : (state.rows ?? [])
    return evs == null ? [[], state, []] : (Array.isArray(evs) || isSeq(evs)) ? [evs as Iterable<unknown>, state, []] : [[], state, [{ index: -1, event: null, reason: "bad_events" }]]
  }
  return Array.isArray(state) || isSeq(state) ? [state as Iterable<unknown>, {}, []] : [[], {}, [{ index: -1, event: null, reason: "bad_state" }]]
}

interface TicketStoreRec { state: string; labels: Array<unknown>; labels_known?: boolean; loose_requeues: number; attempts: number; explicit?: boolean; title?: string; key?: string | null; body?: string; template_ok?: boolean; fresh?: boolean; blockedBy?: unknown; blockers?: unknown; comments?: Array<unknown>; pulls?: Array<UnknownRecord>; priority_override?: number; scope?: ReadonlyArray<string> }
const ensureTicket = (tickets: Map<string, TicketStoreRec>, repo: string, num: number, labels?: Array<unknown>): TicketStoreRec =>
  tickets.get(`${repo}#${num}`) ?? (() => { const r: TicketStoreRec = { state: "OPEN", labels: labels ? [...labels] : [], loose_requeues: 0, attempts: 0 }; tickets.set(`${repo}#${num}`, r); return r })()

function mergeCandidate(store: Map<string, TicketStoreRec>, raw: unknown, idx: number, unknown: Array<UnknownRecord>): string | null {
  if (!isRecord(raw)) { unknown.push({ index: idx, event: "candidate", reason: "bad_candidate" }); return null }
  const repo = asNonEmptyString(raw.repo) ?? (isRecord(raw.repository) ? asNonEmptyString(raw.repository.nameWithOwner) : null), num = ticketInt(hasOwn(raw, "ticket") ? raw.ticket : raw.number)
  if (!repo || num === null) { unknown.push({ index: idx, event: "candidate", reason: "bad_candidate_target" }); return null }
  const rec = ensureTicket(store, repo, num); rec.explicit = true
  if (typeof raw.state === "string") rec.state = raw.state.toUpperCase(); if (typeof raw.title === "string") rec.title = raw.title; if (typeof raw.key === "string") rec.key = raw.key; if (typeof raw.body === "string") rec.body = raw.body
  if (typeof raw.template_ok === "boolean") rec.template_ok = raw.template_ok; if (typeof raw.fresh === "boolean") rec.fresh = raw.fresh
  if (hasOwn(raw, "blockedBy")) rec.blockedBy = raw.blockedBy; if (hasOwn(raw, "blockers")) rec.blockers = raw.blockers
  if (Array.isArray(raw.labels)) { rec.labels = [...raw.labels]; rec.labels_known = true }
  if (Array.isArray(raw.comments)) rec.comments = [...raw.comments]
  if (Array.isArray(raw.pulls)) rec.pulls = raw.pulls.filter(isRecord).map((p) => normalizePr(p, { repo })).filter((p): p is UnknownRecord => p !== null)
  const att = asInt(raw.attempts, 0); if (att !== null) rec.attempts = Math.max(rec.attempts, att)
  if (typeof raw.priority === "number" && Number.isInteger(raw.priority)) rec.priority_override = raw.priority
  const sc = Array.isArray(raw.scope) ? raw.scope : Array.isArray(raw.files) ? raw.files : null
  if (sc) rec.scope = sc.filter((s): s is string => typeof s === "string" && s.length > 0)
  return `${repo}#${num}`
}

export function textBlockerRefs(
  repo: string,
  body: string,
  opts?: { readonly repoKey?: string | null; readonly keyMap?: ReadonlyMap<string, number> }
): ReadonlyArray<readonly [string | null, number | null, string]> {
  if (typeof body !== "string" || !body) return []
  const lines = splitLines(body.replace(DETAILS_RE, " ").replace(FENCED_RE, " "))
  const markers = sectionMarkers(lines, new Map([...DEFAULT_TEMPLATE, "Requires"].map((s) => [canon(s), s])))
  const parts: Array<string> = []
  for (const w of ["Blocked by", "Requires"] as const) {
    const m = markers.find((x) => x[1] === w); if (!m) continue
    const t = sectionText(lines, markers, m, true).replace(COMMENT_RE, "").trim()
    if (t && !["none", "n/a", "nil", "-"].includes(splitLines(t)[0]!.trim().toLowerCase().replace(/[.:]+$/, ""))) parts.push(t)
  }
  const joined = parts.join("\n")
  if (!joined) return []
  const out: Array<readonly [string | null, number | null, string]> = [], seen = new Set<string>()
  const kmap = opts?.keyMap ?? new Map<string, number>(), masked = joined.replace(REPO_REF_RE, " ")
  const add = (tr: string, tn: number, lbl: string) => { const k = `${tr}#${tn}`; if (tn > 0 && !seen.has(k)) { seen.add(k); out.push([tr, tn, lbl]) } }
  for (const m of joined.matchAll(REPO_REF_RE)) add(m[1]!, Number.parseInt(m[2]!, 10), `${m[1]}#${m[2]}`)
  const rkey = opts?.repoKey
  if (rkey) for (const m of masked.matchAll(new RegExp(`\\b${escapeRegex(rkey)}-([0-9]+)\\b`, "g"))) {
    const kn = `${rkey}-${m[1]}`, res = kmap.get(`${repo}#${kn}`)
    if (res === undefined) out.push([null, null, kn]); else add(repo, res, `${kn} (#${res})`)
  }
  for (const m of masked.matchAll(BARE_REF_RE)) add(repo, Number.parseInt(m[1]!, 10), `${repo}#${m[1]}`)
  return out
}

function checkBlockers(repo: string, num: number, rec: TicketStoreRec, rcfg: UnknownRecord, closedTickets: Set<string>, closedPrs: Set<string>, knownRefs: Map<string, string>, keyMap: Map<string, number>, pullsByTicket: Map<string, Array<UnknownRecord>>): readonly [string | null, string | null, readonly [string, string] | null] {
  const openBlockers: Array<readonly [string, number]> = [], rawBb = rec.blockedBy
  if (isRecord(rawBb) && Array.isArray(rawBb.nodes)) {
    const tot = asInt(rawBb.totalCount, 0); if (tot !== null && tot > rawBb.nodes.length) return [`blocker list truncated (${rawBb.nodes.length} of ${tot})`, "blocked", null]
    for (const node of rawBb.nodes) {
      if (!isRecord(node)) return ["unreadable blocker entry", "blocked", null]
      if (String(node.state ?? "OPEN").toUpperCase() !== "OPEN") continue
      const bn = ticketInt(node.number); if (bn === null) return ["unreadable blocker entry", "blocked", null]
      const br = (isRecord(node.repository) ? asNonEmptyString(node.repository.nameWithOwner) : null) ?? (typeof node.url === "string" ? ISSUE_URL_RE.exec(node.url)?.[1] : null) ?? repo
      if (!closedTickets.has(`${br}#${bn}`)) openBlockers.push([br, bn])
    }
  } else if (Array.isArray(rec.blockers)) {
    for (const b of rec.blockers) {
      if (isRecord(b) && String(b.state ?? "OPEN").toUpperCase() === "OPEN") { const bn = ticketInt(b.number ?? b.ticket); if (bn === null) return ["unreadable blocker entry", "blocked", null]; const br = asNonEmptyString(b.repo) ?? repo; if (!closedTickets.has(`${br}#${bn}`)) openBlockers.push([br, bn]) }
      else if (typeof b === "number" && Number.isInteger(b) && !closedTickets.has(`${repo}#${b}`)) openBlockers.push([repo, b])
    }
  }
  const textReasons: Array<string> = [], textOpen: Array<readonly [string, number]> = [], unresolved: Array<string> = [], body = rec.body
  if (typeof body === "string" && body.length > 0) {
    for (const [tr, tn, lbl] of textBlockerRefs(repo, body, { repoKey: asNonEmptyString(rcfg.key), keyMap })) {
      if (tr === null || tn === null) { textReasons.push(`${lbl} is still open`); unresolved.push(lbl) }
      else { const k = `${tr}#${tn}`, kr = knownRefs.get(k); if (!closedTickets.has(k) && !closedPrs.has(k) && kr !== "closed" && kr !== "merged") { textReasons.push(`${lbl} is still open`); textOpen.push([tr, tn]) } }
    }
    const app = approvalReason(body, rec.comments ?? []); if (app) return [app, "approval_required", null]
  }
  const allOpen = Array.from(new Map([...openBlockers, ...textOpen].map((it) => [`${it[0]}#${it[1]}`, it])).values())
  let stack: readonly [string, string] | null = null
  if (unresolved.length === 0 && allOpen.length === 1 && allOpen[0]![0].toLowerCase() === repo.toLowerCase() && allOpen[0]![1] !== num) {
    const bPulls = (pullsByTicket.get(`${allOpen[0]![0]}#${allOpen[0]![1]}`) ?? []).filter((p) => p.state === "open")
    if (bPulls.length === 1) {
      const bp = bPulls[0]!, head = asNonEmptyString(bp.head), branch = asNonEmptyString(bp.branch)
      const blines = new Set(splitLines(String(bp.body ?? "").replace(DETAILS_RE, " ").replace(FENCED_RE, " ")).map((l) => l.trim()))
      if (bp.draft !== true && (bp.base || "main") === "main" && head && SHA_RE.test(head) && branch && BRANCH_RE.test(branch) && blines.has(`Builder check: PASS ${head}`) && !blines.has(`Builder check: FAIL ${head}`)) stack = [`origin/${branch}`, `${bp.number}:${head}`]
    }
  }
  if (openBlockers.length > 0 && !stack) return [`blocked by open ${openBlockers.map(([r, n]) => `${r}#${n}`).join(", ")}${textReasons.length ? `; text blockers: ${textReasons.join("; ")}` : ""}`, "blocked", null]
  if (textReasons.length > 0 && !stack) return [`text blockers: ${textReasons.join("; ")}`, "blocked", null]
  return [null, null, stack]
}

export function ready(state: unknown): Ready {
  const [rawEvents, meta, unknown] = extractInputs(state)
  if (unknown.length > 0) return { start: [], refused: [], parked: [], events: [], unknown }
  const now = asFinite(meta.now), explicitPass = asInt(meta.pass_no)
  for (const [k, v] of [["now", now], ["pass_no", explicitPass]] as const) if (meta[k] != null && v === null) return { start: [], refused: [], parked: [], events: [], unknown: [...unknown, { index: -1, event: null, reason: `bad_${k}` }] }
  const parkAfter = asInt(meta.park_after) ?? DEFAULT_PARK_AFTER, parkLabel = asNonEmptyString(meta.park_label) ?? PARK_LABEL
  const cfgMap: UnknownRecord = isRecord(meta.config ?? meta.cfg) ? ((meta.config ?? meta.cfg) as UnknownRecord) : {}
  const reposCfg: Record<string, UnknownRecord> = Object.fromEntries(Object.entries(DEFAULT_REPOS).map(([k, v]) => [k, { ...v }]))
  if (isRecord(cfgMap.repos)) for (const [rn, rv] of Object.entries(cfgMap.repos)) if (isRecord(rv)) reposCfg[rn] = { ...(reposCfg[rn] ?? {}), ...rv }
  const tmplOk = Array.isArray(cfgMap.template) && cfgMap.template.every((x) => typeof x === "string")
  const templateSecs = tmplOk ? (cfgMap.template as Array<string>) : DEFAULT_TEMPLATE
  if (cfgMap.template != null && !tmplOk) unknown.push({ index: -1, event: "config", reason: "bad_template" })
  const openOnlySecs = strSet(cfgMap.openOnlySections, new Set(DEFAULT_OPEN_ONLY), "openOnlySections", unknown) ?? new Set(DEFAULT_OPEN_ONLY)
  const lblCfg: UnknownRecord = isRecord(cfgMap.labels) ? cfgMap.labels : {}
  const validTypes = strSet(lblCfg.type, new Set(VALID_TYPES), "label_type", unknown) ?? new Set(VALID_TYPES)
  const validStages = strSet(lblCfg.stage, new Set(VALID_STAGES), "label_stage", unknown) ?? new Set(VALID_STAGES)
  const validPrios = strSet(lblCfg.priority, new Set(VALID_PRIORITIES), "label_priority", unknown) ?? new Set(VALID_PRIORITIES)
  const vbRaw = strSet(lblCfg.builder, null, "label_builder", unknown), validReviewers = strSet(lblCfg.reviewer, null, "label_reviewer", unknown)
  const validBuilders = vbRaw !== null ? new Set([...vbRaw, ...Object.keys(LEGACY_BUILDERS)]) : null

  const tickets = new Map<string, TicketStoreRec>(), keyMap = new Map<string, number>(), knownRefs = new Map<string, string>(), prState = new Map<string, UnknownRecord>(), prVerdict = new Map<string, string>()
  const claimsActive = new Map<string, { repo: string; ticket: number; files: ReadonlyArray<string>; thread: string | null; ts: number; lease: number | null; expires_at: number | null }>(), leaseLimits = new Map<string, number>()
  const activeRuns = new Map<string, Map<string, { ts: number; att: string | null; keys: Set<string> }>>(), runIdx = new Map<string, readonly [string, string]>()
  const refusalHist = new Map<string, { reason: string; count: number; last_pass: number | null; last_tick: number; parked: boolean; parked_reason?: string }>(), wastedRuns = new Map<string, Set<string>>()
  const closedTickets = new Set<string>(), closedPrs = new Set<string>(), corruptRepos = new Set<string>()
  let tickCount = 0, lastTs = 0.0, latestSlots: { live?: number; cap?: number } = {}
  const runAliasKey = (tag: string, val: unknown): string | null => tag === "i" ? (val != null ? `i:${typeof val === "number" ? "n" : "s"}:${val}` : null) : (typeof val === "string" && val ? `${tag}:${val}` : null)
  const registerRun = (tk: string, rid: string, tsVal: number, attS: string | null, itemV: unknown, thrV: string | null) => {
    const bucket = activeRuns.get(tk) ?? new Map(); activeRuns.set(tk, bucket)
    let run = bucket.get(rid); if (!run) { run = { ts: tsVal, att: attS, keys: new Set() }; bucket.set(rid, run) }
    if (tsVal > 0 && run.ts <= 0) run.ts = tsVal; if (attS) run.att = attS
    for (const [t, v] of [["a", attS], ["i", itemV], ["t", thrV]] as const) { const rk = runAliasKey(t, v); if (rk) { run.keys.add(rk); runIdx.set(rk, [tk, rid]) } }
  }
  const retireRun = (tk: string, rid: string) => { const b = activeRuns.get(tk), r = b?.get(rid); if (!b || !r) return; b.delete(rid); for (const rk of r.keys) { const h = runIdx.get(rk); if (h && h[0] === tk && h[1] === rid) runIdx.delete(rk) } if (b.size === 0) activeRuns.delete(tk) }
  const clearRuns = (tk: string) => { const b = activeRuns.get(tk); if (b) for (const rid of Array.from(b.keys())) retireRun(tk, rid) }
  const dropClaims = (repo: string, num: number) => { for (const [k, c] of Array.from(claimsActive.entries())) if (c.repo === repo && c.ticket === num) claimsActive.delete(k) }

  let idx = -1
  for (const raw of rawEvents) {
    idx += 1; const [ev, d, err] = shapeError(raw)
    if (err !== null || !ev) { unknown.push({ index: idx, event: ev, reason: err }); if (ev && CRITICAL_STATE_EVS.has(ev)) corruptRepos.add((isRecord(raw) ? asNonEmptyString(raw.repo) : null) ?? "*"); continue }
    const recRaw = raw as UnknownRecord, ts = asFinite(recRaw.ts); if (ts !== null && ts > lastTs) lastTs = ts
    const repo = asNonEmptyString(recRaw.repo), tnum = ticketInt(recRaw.ticket), pnum = ticketInt(recRaw.pr), att = recRaw.attempt, thr = asNonEmptyString(recRaw.thread), item = recRaw.item

    if (ev === "start_pass" || ev === "tick") {
      if (d.checkpoint === true && Array.isArray(d.seen)) {
        const cpPass = asInt(d.pass), cpTick = asInt(d.tick, 0)
        for (const e of d.seen) if (Array.isArray(e) && e.length === 3) { const er = asNonEmptyString(e[0]), en = ticketInt(e[1]), rs = asNonEmptyString(e[2]), h = er && en !== null ? refusalHist.get(`${er}#${en}`) : undefined; if (h && rs && h.reason === rs) { h.count += 1; if (cpPass !== null) h.last_pass = cpPass; if (cpTick !== null) h.last_tick = cpTick } }
      } else tickCount += 1
    } else if (ev === "slots") { const ls = asInt(d.live, -Infinity), cs = asInt(d.cap, -Infinity); if (ls !== null && cs !== null) latestSlots = { live: ls, cap: cs } }
    else if (ev === "claim_lease_learned" && isRecord(d.limits)) { for (const [k, v] of Object.entries(d.limits)) { const fv = asFinite(v); if (fv && fv > 0) leaseLimits.set(k, fv) } }
    else if (ev === "claim") {
      const cid = String(d.claim_id); if (d.action === "release") claimsActive.delete(cid)
      else if (repo && tnum !== null) {
        const prev = claimsActive.get(cid), files = Array.isArray(d.files) ? (d.files as Array<string>) : [], exp = asFinite(d.expires_at), lv = asFinite(d.lease)
        claimsActive.set(cid, { repo, ticket: tnum, files: files.length > 0 ? narrowed(files) : (prev?.files ?? []), thread: thr ?? asNonEmptyString(d.thread) ?? prev?.thread ?? null, ts: ts ?? prev?.ts ?? 0.0, lease: lv ?? prev?.lease ?? null, expires_at: exp === null && prev && ts === null ? prev.expires_at : exp })
      }
    } else if (ev === "claim_released") { const cid = asNonEmptyString(d.claim_id); if (cid) claimsActive.delete(cid); else if (repo && tnum !== null) dropClaims(repo, tnum) }
    else if (ev === "ticket_opened" && repo && tnum !== null) {
      const tkey = asNonEmptyString(d.key); if (tkey) keyMap.set(`${repo}#${tkey}`, tnum)
      const rec = ensureTicket(tickets, repo, tnum); rec.state = "OPEN"; rec.labels = Array.isArray(d.labels) ? d.labels.filter((x): x is string => typeof x === "string") : []; rec.labels_known = true; rec.key = tkey ?? rec.key
      if (typeof d.body === "string") rec.body = d.body; else rec.template_ok = typeof d.template_ok === "boolean" ? d.template_ok : true
      if (Array.isArray(d.scope)) rec.scope = d.scope.filter((x): x is string => typeof x === "string")
      closedTickets.delete(`${repo}#${tnum}`); knownRefs.set(`${repo}#${tnum}`, "open"); refusalHist.delete(`${repo}#${tnum}`)
    } else if (ev === "ticket_updated" && repo && tnum !== null) {
      const rec = ensureTicket(tickets, repo, tnum); let chg = false
      if (Array.isArray(d.labels)) { const nl = d.labels.filter((x): x is string => typeof x === "string"); if (JSON.stringify(nl) !== JSON.stringify(rec.labels)) { rec.labels = nl; rec.labels_known = true; chg = true } }
      if (typeof d.body === "string" && d.body !== rec.body) { rec.body = d.body; chg = true }
      if (typeof d.state === "string") { const ns = d.state.toUpperCase(); if (ns !== rec.state) { rec.state = ns; chg = true; if (ns === "OPEN") closedTickets.delete(`${repo}#${tnum}`) } }
      if (chg) refusalHist.delete(`${repo}#${tnum}`)
    } else if (ev === "ticket_unparked" && repo && tnum !== null) { refusalHist.delete(`${repo}#${tnum}`); wastedRuns.delete(`${repo.toLowerCase()}#${tnum}`) }
    else if (ev === "ticket_closed" && repo && tnum !== null) { const k = `${repo}#${tnum}`; closedTickets.add(k); knownRefs.set(k, "closed"); clearRuns(k); refusalHist.delete(k); dropClaims(repo, tnum); const r = tickets.get(k); if (r) r.state = "CLOSED" }
    else if (ev === "ticket_started" && repo && tnum !== null) {
      const rec = ensureTicket(tickets, repo, tnum), attN = asInt(att) ?? rec.attempts + 1; rec.attempts = Math.max(rec.attempts + 1, attN)
      if (Array.isArray(d.scope)) rec.scope = d.scope.filter((x): x is string => typeof x === "string")
      if (asNonEmptyString(d.taskType) && !rec.labels_known) { rec.labels = ["stage:todo", `type:${d.taskType}`]; rec.labels_known = true }
      const attS = `ticket:${repo}#${tnum}:a${attN}`, k = `${repo}#${tnum}`; registerRun(k, attS, ts ?? 0.0, attS, item, thr); refusalHist.delete(k)
    } else if (ev === "enqueued" || ev === "attempt_started" || ev === "launched") {
      const m = !repo && typeof att === "string" ? REQ_TICKET_RE.exec(att) : null, tk = repo && tnum !== null ? `${repo}#${tnum}` : (m?.[1] && m[2] ? `${m[1]}#${Number.parseInt(m[2], 10)}` : null), rk = recRaw.kind
      if (tk && rk !== "gate" && rk !== "review" && rk !== "fix" && rk !== "prereview" && (ev !== "enqueued" || rk == null || rk === "build")) {
        const attS = typeof att === "string" ? att : asInt(att) !== null ? `ticket:${tk}:a${att}` : null
        let hit: readonly [string, string] | undefined; for (const [t, v] of [["a", attS], ["i", item], ["t", thr]] as const) { const ak = runAliasKey(t, v); if (ak && runIdx.has(ak)) { hit = runIdx.get(ak); break } }
        registerRun(tk, hit?.[0] === tk ? hit[1] : (attS ?? (item != null ? `item:${item}` : thr ? `thr:${thr}` : `seq:${idx}`)), ts ?? 0.0, attS, item, thr)
      }
    } else if (["attempt_ended", "job_ended", "thread_ended", "dropped", "launch_failed", "run_reaped", "dead_run_reported"].includes(ev)) {
      const attK = typeof att === "string" ? att : repo && tnum !== null && asInt(att) !== null ? `ticket:${repo}#${tnum}:a${att}` : (ev === "run_reaped" || ev === "dead_run_reported" ? asNonEmptyString(d.run_id) : null)
      let hit: readonly [string, string] | undefined; for (const [t, v] of [["a", attK], ["i", item], ["t", thr]] as const) { const ak = runAliasKey(t, v); if (ak && runIdx.has(ak)) { hit = runIdx.get(ak); break } }
      if (!hit && ev !== "dead_run_reported" && repo && tnum !== null && att == null && item == null && thr === null) { const b = activeRuns.get(`${repo}#${tnum}`); if (b?.size === 1) hit = [`${repo}#${tnum}`, b.keys().next().value!] }
      if (hit && ev !== "dead_run_reported") retireRun(hit[0], hit[1])
      const m = typeof attK === "string" ? REQ_TICKET_RE.exec(attK) : null, wtk = hit ? hit[0].toLowerCase() : repo && tnum !== null ? `${repo.toLowerCase()}#${tnum}` : (m?.[1] && m[2] ? `${m[1].toLowerCase()}#${Number.parseInt(m[2], 10)}` : null)
      if (wtk && (recRaw.kind == null || recRaw.kind === "build") && !(typeof attK === "string" && ["gate:", "fix:", "review:", "prereview:", "prereview-fix:", "vote:", "check:"].some((p) => attK.startsWith(p)))) {
        const outS = (asNonEmptyString(d.status) ?? asNonEmptyString(d.outcome) ?? "").toLowerCase()
        if ((ev === "attempt_ended" && (outS === "failed" || outS === "cut")) || (ev === "run_reaped" && d.category !== "superseded" && !["pr_merged", "ticket_closed", "newer_attempt", "head_moved"].includes(String(d.reason ?? ""))) || ev === "dead_run_reported") {
          const s = wastedRuns.get(wtk) ?? new Set(); s.add(String(hit ? hit[1] : attK ?? thr ?? `${ev}:${idx}`).toLowerCase()); wastedRuns.set(wtk, s)
        }
      }
      if (ev === "thread_ended" && thr) for (const [k, c] of Array.from(claimsActive.entries())) if (c.thread === thr) claimsActive.delete(k)
    } else if (ev === "gate_verdict" && repo && pnum !== null) { const v = asNonEmptyString(d.verdict); if (v) prVerdict.set(`${repo}#${pnum}`, v) }
    else if ((ev === "pr_opened" || ev === "pr_head") && repo && pnum !== null) { const n = normalizePr({ ...d, head: recRaw.head, ticket: tnum, state: "open" }, { repo, prNum: pnum }); if (n) putPr(prState, n); knownRefs.set(`${repo}#${pnum}`, "open") }
    else if (ev === "pr_closed" && repo && pnum !== null) { const k = `${repo}#${pnum}`; prState.set(k, { ...(prState.get(k) ?? { repo, number: pnum, merged: false, partial: false }), state: "closed" }); closedPrs.add(k); knownRefs.set(k, "closed") }
    else if ((ev === "merged" || ev === "merged_outside_lane") && repo && pnum !== null) {
      const n = normalizePr({ ...d, ticket: tnum, state: "merged", merged: true, merged_at: d.merged_at ?? ts }, { repo, prNum: pnum, forcedMerged: true })
      if (n) {
        const prRec = putPr(prState, n), vEff = asNonEmptyString(d.verdict) ?? prVerdict.get(`${repo}#${pnum}`)
        if (vEff === "FAIL" && repo === "shyamsivakumar/mac-ops" && tnum !== null) {
          prRec.loose_fail = true; const rec = ensureTicket(tickets, repo, tnum, ["stage:todo"]); rec.labels_known = true; rec.loose_requeues += 1
          if (!rec.labels.some((l) => (isRecord(l) ? l.name : l) === "stage:todo")) rec.labels = [...rec.labels.filter((l) => !String(l).startsWith("stage:")), "stage:todo"]
          clearRuns(`${repo}#${tnum}`)
        }
      }
      closedPrs.add(`${repo}#${pnum}`); knownRefs.set(`${repo}#${pnum}`, "merged"); if (tnum !== null) dropClaims(repo, tnum)
    } else if (ev === "partial_merged" && repo && pnum !== null) {
      const pk = `${repo}#${pnum}`; prState.set(pk, { ...(prState.get(pk) ?? { repo, number: pnum }), repo, number: pnum, partial: true, merged: true, state: "merged", ...(tnum !== null ? { ticket: tnum } : {}) }); if (tnum !== null) clearRuns(`${repo}#${tnum}`)
    } else if (ev === "start_refused" && repo && tnum !== null) {
      const reason = String(d.reason), evPass = asInt(d.pass) ?? asInt(d.first_pass), k = `${repo}#${tnum}`, prev = refusalHist.get(k)
      const hist = prev && prev.reason === reason ? prev : { reason, count: 0, last_pass: evPass, last_tick: tickCount, parked: false }
      hist.count = prev && prev.reason === reason ? (hist.count ?? 1) + 1 : 1; hist.last_tick = tickCount; if (evPass !== null) hist.last_pass = evPass
      if (d.parked === true) { hist.parked = true; hist.parked_reason = reason }
      refusalHist.set(k, hist)
    } else if (ev === "ticket_parked" && repo && tnum !== null) {
      const reason = String(d.reason), k = `${repo}#${tnum}`, hist = refusalHist.get(k) ?? { reason, count: parkAfter, last_pass: asInt(d.pass), last_tick: tickCount, parked: true }
      hist.parked = true; hist.parked_reason = reason; hist.reason = reason; const cv = asInt(d.consecutive); if (cv !== null) hist.count = Math.max(hist.count ?? 0, cv); refusalHist.set(k, hist)
    }
  }

  let runIdxExt = -1
  for (const rv of iterVals(meta.runs) ?? []) {
    runIdxExt += 1; if (!isRecord(rv)) continue
    const stL = String(rv.status ?? "running").toLowerCase(), rk = rv.kind, rr = asNonEmptyString(rv.repo), rt = ticketInt(rv.ticket)
    if (["running", "queued", "active", "starting", "preparing", "waiting"].includes(stL) && rk !== "gate" && rk !== "review" && rk !== "fix" && rk !== "prereview" && rr && rt !== null) {
      registerRun(`${rr}#${rt}`, asNonEmptyString(rv.attempt) ?? `ext-run-${runIdxExt}`, asFinite(rv.ts) ?? 0.0, asNonEmptyString(rv.attempt), rv.item, asNonEmptyString(rv.thread))
    }
  }
  let explicitKeys: Set<string> | null = null
  const candSrc = hasOwn(meta, "tickets") ? meta.tickets : hasOwn(meta, "candidates") ? meta.candidates : meta.issues
  if (candSrc != null) {
    explicitKeys = new Set<string>(); const candIt = iterVals(candSrc)
    if (candIt) candIt.forEach((c, i) => { const k = mergeCandidate(tickets, c, i, unknown); if (k) explicitKeys!.add(k) }); else unknown.push({ index: -1, event: "candidates", reason: "bad_candidates" })
  }
  for (const pk of ["prs", "pulls", "open_prs", "merged_prs"] as const) for (const rp of iterVals(meta[pk]) ?? []) if (isRecord(rp)) { const n = normalizePr(rp, { forcedMerged: pk === "merged_prs" }); if (n) putPr(prState, n) }
  let extClaimIdx = -1
  for (const c of iterVals(meta.claims) ?? []) {
    extClaimIdx += 1; if (!isRecord(c)) continue; const r = asNonEmptyString(c.repo), tn = ticketInt(c.ticket)
    if (r && tn !== null && Array.isArray(c.files)) { const cf = narrowed(c.files.filter((f): f is string => typeof f === "string")); if (cf.length > 0) claimsActive.set(asNonEmptyString(c.claim_id) ?? `ext-${extClaimIdx}`, { repo: r, ticket: tn, files: cf, thread: asNonEmptyString(c.thread), ts: asFinite(c.ts) ?? 0.0, lease: asFinite(c.lease), expires_at: asFinite(c.expires_at) }) }
  }
  if (meta.ref_states instanceof Map) for (const [rk, rv] of meta.ref_states.entries()) { if (Array.isArray(rk) && rk.length === 2 && typeof rk[0] === "string" && typeof rv === "string") { const rn = ticketInt(rk[1]); if (rn !== null) knownRefs.set(`${rk[0]}#${rn}`, rv.toLowerCase()) } }
  else if (isRecord(meta.ref_states)) for (const [k, rv] of Object.entries(meta.ref_states)) { const ps = rsplit1(k, "#"); if (ps.length === 2 && typeof rv === "string") { const rn = ticketInt(ps[1]); if (rn !== null) knownRefs.set(`${ps[0]}#${rn}`, rv.toLowerCase()) } }

  const effNow = now ?? (lastTs > 0 ? lastTs : null)
  const liveClaims = Array.from(claimsActive.values()).filter((c) => {
    if (closedTickets.has(`${c.repo}#${c.ticket}`)) return false
    if (effNow !== null) {
      if (typeof c.expires_at === "number" && c.expires_at <= effNow) return false
      if (c.expires_at === null && c.ts > 0) { const tt = splitLabels(tickets.get(`${c.repo}#${c.ticket}`)?.labels ?? [])[0].type!; if (c.ts + (c.lease ?? leaseLimits.get(tt.length === 1 ? tt[0]! : "") ?? leaseLimits.get("") ?? DEFAULT_LEASE) <= effNow) return false }
    }
    return true
  })
  const pullsByTicket = new Map<string, Array<UnknownRecord>>()
  for (const p of prState.values()) { const tn = ticketInt(p.ticket); if (tn !== null) { const k = `${String(p.repo)}#${tn}`, a = pullsByTicket.get(k) ?? []; a.push(p); pullsByTicket.set(k, a) } }

  const rawL1 = hasOwn(meta, "load1") ? meta.load1 : meta.load, load1 = asFinite(rawL1), load5 = asFinite(meta.load5); let maxPerPass = asInt(meta.max_starts_per_pass, 0)
  for (const [rv, val, rsn] of [[rawL1, load1, "bad_load"], [meta.load5, load5, "bad_load5"], [meta.max_starts_per_pass, maxPerPass, "bad_max_starts_per_pass"]] as const) if (rv != null && val === null) return { start: [], refused: [], parked: [], events: [], unknown: [...unknown, { index: -1, event: null, reason: rsn }] }
  if (maxPerPass === null && (load1 !== null || load5 !== null)) maxPerPass = (load1 !== null && load1 > 20) || (load5 !== null && load5 >= 28) ? 1 : 3

  const maxBuildersMap = new Map<string, number>(), badCapRepos = new Set<string>(), mbFromRepos: UnknownRecord = Object.fromEntries(Object.entries(reposCfg).filter(([, v]) => hasOwn(v, "maxBuilders")).map(([r, v]) => [r, v.maxBuilders]))
  for (const src of [mbFromRepos, isRecord(meta.max_builders) ? meta.max_builders : {}]) for (const [r, mb] of Object.entries(src)) { const mv = asInt(mb, 0); if (mv === null) { unknown.push({ index: -1, event: "config", reason: "bad_max_builders" }); badCapRepos.add(r) } else { maxBuildersMap.set(r, mv); badCapRepos.delete(r) } }
  const killSwitch = Boolean(meta.kill_switch || meta.dispatch_stopped), holdStarts = Boolean(meta.hold_starts), frozen = Boolean(meta.frozen)
  const planTickets = new Set<number>(Array.isArray(meta.plan_tickets) || isSeq(meta.plan_tickets) ? Array.from(meta.plan_tickets as Iterable<unknown>).filter((x): x is number => typeof x === "number" && Number.isInteger(x)) : [])
  const liveBuilders = asInt(meta.live_builders, -Infinity) ?? (Array.isArray(meta.watch) || meta.watch instanceof Set ? Array.from(meta.watch as Iterable<unknown>).length : activeRuns.size)
  const usedSlots = hasOwn(meta, "used_slots") ? asInt(meta.used_slots, 0) : (latestSlots.live ?? null), slotCap = [meta.slot_cap, meta.cap, latestSlots.cap].map((c) => asInt(c, 0)).find((v) => v !== null) ?? null
  const buildSlots = asInt(meta.build_slots, 0), buildCap = [meta.build_cap, meta.build_limit].map((c) => asInt(c, 0)).find((v) => v !== null) ?? null

  const starts: Array<StartCandidate> = [], refusals: Array<Refusal> = [], parkedActions: Array<ParkAction> = [], outEvents: Array<UnknownRecord> = [], passSeen: Array<[string, number, string]> = [], repoStarted = new Map<string, number>(), batchClaims = [...liveClaims]
  const refuse = (repo: string, num: number, reason: string, category: string, labeledParked = false) => {
    const hist = refusalHist.get(`${repo}#${num}`)
    if (labeledParked || (hist?.parked && hist.parked_reason === reason)) { refusals.push({ repo, ticket: num, reason: `parked: ${hist?.parked_reason || reason}`, category: "parked", log: false, consecutive: Math.max(parkAfter, hist?.count ?? parkAfter), park: false }); return }
    const cur = explicitPass ?? (tickCount > 0 ? tickCount : null), prevP = hist ? (explicitPass !== null ? hist.last_pass : hist.last_tick ?? tickCount) : null
    const [cons, logNow] = hist && hist.reason === reason ? (cur === null ? [(hist.count ?? 1) + 1, false] : prevP === cur ? [Math.max(1, hist.count ?? 1), false] : prevP === cur - 1 ? [(hist.count ?? 1) + 1, false] : [1, true]) : [1, true]
    const shouldPark = PARKABLE.has(category) && cons >= parkAfter, comment = `Parked by Harness: start refused ${cons} passes in a row (${reason}). Fix the ticket and remove \`${parkLabel}\` to retry.`
    refusals.push({ repo, ticket: num, reason, category, log: logNow, consecutive: cons, park: shouldPark })
    if (shouldPark) parkedActions.push({ repo, ticket: num, reason, label: parkLabel, comment, consecutive: cons })
    if (logNow) outEvents.push({ event: "start_refused", repo, ticket: num, data: { reason, category, consecutive: cons, parked: shouldPark, ...(explicitPass !== null ? { pass: explicitPass } : {}) } })
    else if (shouldPark) outEvents.push({ event: "ticket_parked", repo, ticket: num, data: { reason, category, label: parkLabel, comment, consecutive: cons } })
    else if (PARKABLE.has(category) && cur !== null && !(hist && (explicitPass !== null ? hist.last_pass : hist.last_tick) === cur)) passSeen.push([repo, num, reason])
  }

  const sortItems = Array.from(tickets.keys()).filter((k) => explicitKeys === null || explicitKeys.has(k)).map((k) => {
    const [repo, numStr] = rsplit1(k, "#") as [string, string], num = Number.parseInt(numStr, 10), rec = tickets.get(k)!
    let prio = 999
    if (typeof rec.priority_override === "number" && Number.isInteger(rec.priority_override)) prio = rec.priority_override
    else for (const rp of splitLabels(rec.labels ?? [])[0].priority!) { const p = asciiPosInt(rp); if (p !== null && p < prio) prio = p }
    return { repo, num, rec, prio }
  }).sort((a, b) => a.prio - b.prio || a.num - b.num || cmpStr(a.repo, b.repo))

  for (const { repo, num, rec } of sortItems) {
    if (rec.state !== "OPEN" && !rec.explicit) continue
    const [groups, hasParkLabel] = splitLabels(rec.labels ?? [])
    if (hasParkLabel) { refuse(repo, num, refusalHist.get(`${repo}#${num}`)?.parked_reason || "labeled stage:parked", "parked", true); continue }
    const comments = rec.comments ?? [], tPulls = [...(pullsByTicket.get(`${repo}#${num}`) ?? []), ...(rec.pulls ?? [])], openPrsT = tPulls.filter((p) => p.state === "open")
    if (openPrsT.length > 0) {
      const best = openPrsT.reduce((b, p) => ((parseIso(p.createdAt) ?? 0) > (parseIso(b.createdAt) ?? 0) || ((parseIso(p.createdAt) ?? 0) === (parseIso(b.createdAt) ?? 0) && (ticketInt(p.number) ?? 0) > (ticketInt(b.number) ?? 0))) ? p : b)
      refuse(repo, num, `open pull request #${String(best.number)} already references this issue`, "open_pr"); continue
    }
    const rTs = restartTs(comments), closedVia = new Set<number>()
    for (const c of comments) if (isRecord(c)) for (const m of String(c.body ?? "").matchAll(CLOSE_PASS_RE)) closedVia.add(Number.parseInt(m[1]!, 10))
    const blockingMerged = tPulls.filter((p) => p.merged && !p.partial && (rTs === null || parseIso(p.mergedAt) === null || parseIso(p.mergedAt)! > rTs) && !(p.loose_fail && (rec.loose_requeues ?? 0) <= MAX_LOOSE_REQUEUES) && (!Array.isArray(p.files) || p.files.length === 0 || p.files.some((f) => typeof f === "string" && delivers(f)) || closedVia.has(ticketInt(p.number) ?? -1)))
    if (blockingMerged.length > 0) {
      const best = blockingMerged.reduce((b, p) => ((parseIso(p.mergedAt) ?? 0) > (parseIso(b.mergedAt) ?? 0) || ((parseIso(p.mergedAt) ?? 0) === (parseIso(b.mergedAt) ?? 0) && (ticketInt(p.number) ?? 0) > (ticketInt(b.number) ?? 0))) ? p : b)
      refuse(repo, num, `already merged via #${String(best.number)}; close the issue`, "already_merged"); continue
    }
    if (groups.hold!.length > 0) { refuse(repo, num, `on hold (${HOLD_LABEL}); only Shyam clears it`, "hold"); continue }
    if (rec.state !== "OPEN") { refuse(repo, num, `issue is ${String(rec.state ?? "closed").toLowerCase()}`, "closed"); continue }
    let rcfg: UnknownRecord | undefined = reposCfg[repo]
    if (!rcfg && meta.strict_repos) { refuse(repo, num, `repo ${repo} is not configured`, "repo_unconfigured"); continue }
    rcfg ??= {}; if (hasOwn(rcfg, "key") && rcfg.key === null) { refuse(repo, num, `repo ${repo} has no key configured`, "key"); continue }
    const title = asNonEmptyString(rec.title), rkey = asNonEmptyString(rcfg.key)
    if (title && rkey) { const km = TITLE_KEY_RE.exec(title); if (!km) { refuse(repo, num, "missing key in title", "key"); continue } if (km[1] !== rkey) { refuse(repo, num, `key prefix ${km[1]} does not match repo key ${rkey}`, "key"); continue } rec.key = km[0] }

    const { type: gt, stage: gs, priority: gp, builder: gb, reviewer: gr } = groups as Record<"type" | "stage" | "priority" | "builder" | "reviewer", Array<string>>
    let lblErr: readonly [string, string] | null = gt.length === 0 ? ["missing type label", "type_label"] : gt.length !== 1 ? [`needs exactly one type label, found ${gt.length}`, "type_label"] : !validTypes.has(gt[0]!) ? [`unknown type label ${gt[0]}`, "type_label"] : gs.length !== 1 ? [`needs exactly one stage label, found ${gs.length}`, "stage_label"] : !validStages.has(gs[0]!) ? [`unknown stage label ${gs[0]}`, "stage_label"] : null
    if (!lblErr) for (const f of ["priority", "builder", "reviewer"] as const) if (groups[f]!.length > 1) { lblErr = [`more than one ${f} label: ${groups[f]!.join(", ")}`, "label"]; break }
    if (!lblErr) { if (gp.length > 0 && !validPrios.has(gp[0]!)) lblErr = [`unknown priority label ${gp[0]}`, "label"]; else if (validBuilders && gb.length > 0 && !validBuilders.has(gb[0]!)) lblErr = [`unknown builder alias ${gb[0]}`, "label"]; else if (validReviewers && gr.length > 0 && !validReviewers.has(gr[0]!)) lblErr = [`unknown reviewer alias ${gr[0]}`, "label"] }
    if (lblErr) { refuse(repo, num, lblErr[0], lblErr[1]); continue }

    if (typeof rec.body === "string") {
      const badSecs = Object.entries(templateStatus(rec.body, templateSecs, openOnlySecs)).filter(([, v]) => v !== "ok")
      if (badSecs.length > 0) { refuse(repo, num, "template sections " + badSecs.map(([s, v]) => `${s} (${v})`).join(", "), "template"); continue }
    } else if (rec.template_ok !== true) { refuse(repo, num, "template incomplete", "template"); continue }

    const [bReason, bCat, stack] = checkBlockers(repo, num, rec, rcfg, closedTickets, closedPrs, knownRefs, keyMap, pullsByTicket)
    if (bReason && bCat) { refuse(repo, num, bReason, bCat); continue }
    if (corruptRepos.has("*") || corruptRepos.has(repo)) { refuse(repo, num, "claim or run state unreadable", "unreadable_state"); continue }
    const runsT = activeRuns.get(`${repo}#${num}`)
    if (runsT && Array.from(runsT.values()).some((r) => effNow === null || r.ts <= 0 || effNow - r.ts < SIDE_EFFECT_WINDOW || Boolean(r.att))) {
      refuse(repo, num, `already active (${Array.from(runsT.values()).find((r) => Boolean(r.att))?.att ?? "in flight"})`, "active"); continue
    }
    const wc = wastedRuns.get(`${repo.toLowerCase()}#${num}`)?.size ?? 0
    if (!rec.fresh && tPulls.length === 0 && ((meta.enforce_attempt_cap && rec.attempts >= MAX_ATTEMPTS_WITHOUT_PR) || wc >= MAX_ATTEMPTS_WITHOUT_PR)) {
      refuse(repo, num, wc >= MAX_ATTEMPTS_WITHOUT_PR ? `${wc} wasted runs ended without a pull request` : `${rec.attempts} attempts ended without a pull request`, "attempts_cap"); continue
    }
    let scope: ReadonlyArray<string> = []
    if (rec.scope && rec.scope.length > 0) scope = narrowed(rec.scope)
    else if (typeof rec.body === "string") { if (extractScopeEntries(rec.body).length === 0) { refuse(repo, num, "scope_missing", "scope_missing"); continue } scope = narrowed(extractScope(rec.body)) }
    let ovHit: readonly [number, string] | null = null
    for (const c of batchClaims) if (c.repo === repo && c.ticket !== num) { for (const sf of scope) if (c.files.some((cf) => overlaps(sf, cf))) { ovHit = [c.ticket, sf]; break } if (ovHit) break }
    if (ovHit) { refuse(repo, num, `overlaps #${ovHit[0]} on ${ovHit[1]}`, "claim_overlap"); continue }

    const ownHot = new Set((Array.isArray(rcfg.hotFiles) ? rcfg.hotFiles : []).filter((h): h is string => typeof h === "string").map((hp) => hp.replace(/^\.\//, "")).filter((h) => scope.some((sf) => h === sf.replace(/^\.\//, "") || (sf.endsWith("/") && h.startsWith(sf)))))
    if (ownHot.size > 0) {
      let hh: readonly [string, number] | null = null
      for (const p of prState.values()) if (p.repo === repo && p.state === "open" && p.ticket !== num && Array.isArray(p.files)) { const pf = p.files.find((f): f is string => typeof f === "string" && ownHot.has(f.replace(/^\.\//, ""))); if (pf) { hh = [pf.replace(/^\.\//, ""), Number(p.number)]; break } }
      if (hh) { refuse(repo, num, `hot file ${hh[0]} is changed by open PR #${hh[1]}`, "hot_file"); continue }
    }
    const mb = maxBuildersMap.get(repo), ra = Array.from(activeRuns.keys()).filter((k) => rsplit1(k, "#")[0] === repo).length + (repoStarted.get(repo) ?? 0), ns = starts.length
    const capErr: readonly [string, string] | null = (frozen && !planTickets.has(num)) ? ["frozen (non-plan ticket)", "frozen"]
      : badCapRepos.has(repo) ? [`${repo} maxBuilders config invalid`, "unreadable_state"]
      : mb === 0 ? [`${repo} builders are paused (maxBuilders=0)`, "paused"]
      : killSwitch ? ["dispatch stopped or kill switch on", "load"] : holdStarts ? ["starts held", "load"]
      : load5 !== null && load5 >= 40 ? [`load5 ${load5.toFixed(1)} >= 40`, "load"]
      : load1 !== null && load1 > 20 && liveBuilders + ns >= 6 ? [`load ${load1.toFixed(1)} > 20 with ${liveBuilders + ns} live builders`, "load"]
      : maxPerPass !== null && ns >= maxPerPass ? [`per-pass start cap reached (${maxPerPass})`, "load"]
      : slotCap !== null && usedSlots !== null && usedSlots + ns >= slotCap ? [`slots full (${usedSlots + ns}/${slotCap})`, "load"]
      : buildCap !== null && buildSlots !== null && buildSlots + ns >= buildCap ? [`build slots full (${buildSlots + ns}/${buildCap})`, "load"]
      : mb !== undefined && mb > 0 && ra >= mb ? [`${repo} maxBuilders=${mb} reached (${ra})`, "load"] : null
    if (capErr) { refuse(repo, num, capErr[0], capErr[1]); continue }
    starts.push({ repo, ticket: num, key: asNonEmptyString(rec.key), attempt: (rec.attempts ?? 0) + 1, priority: typeof rec.priority_override === "number" && Number.isInteger(rec.priority_override) ? rec.priority_override : gp.length > 0 ? asciiPosInt(gp[0]!) : null, ticket_type: gt[0]!, scope, stacked_on: stack?.[1] ?? null, stack_ref: stack?.[0] ?? null })
    repoStarted.set(repo, (repoStarted.get(repo) ?? 0) + 1)
    if (scope.length > 0) batchClaims.push({ repo, ticket: num, files: scope, thread: null, ts: 0, lease: null, expires_at: null })
  }
  if (passSeen.length > 0) outEvents.push({ event: "start_pass", data: { checkpoint: true, seen: passSeen, ...(explicitPass !== null ? { pass: explicitPass } : { tick: tickCount }) } })
  return { start: starts, refused: refusals, parked: parkedActions, events: outEvents, unknown }
}
export const readyEffect = (state: unknown): Effect.Effect<Ready> => Effect.sync(() => ready(state))
