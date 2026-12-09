import { Effect, Schema } from "effect"
import * as gate from "./gate"
import { asInt, asPosInt, hasOwn, isRecord, isSeq, KNOWN_EVENTS, splitLines, type UnknownRecord } from "./util"

export const GATE_ROUND_CAP = 3, KEEP_FIXING_LABEL = "gate:keep-fixing", BRIEF_LIMIT = 6000, OPEN_FINDINGS_NONE = "Open critical or major findings: none"
const PR_REF_RE = /^([^/\s#]+\/[^/\s#]+)#([1-9][0-9]*)(?:@([0-9a-fA-F]{7,40}))?$/
const JSON_BLOCK_RE = /```json\s*(\{.*?\})\s*```/gs, FINDING_LINE_RE = /\[(critical|major|minor)\]\s+(\S+?):(\d+)(.*)/g
const CODE_LOC_RE = new RegExp("(?:^|[\\s(`'\"])(?!https?://)(?:[A-Za-z0-9_.-]+/[A-Za-z0-9_./-]+|[A-Za-z0-9_.-]+\\.(?:py|ts|tsx|js|jsx|sh|bash|zsh|json|md|yml|yaml|toml|go|rs|swift|tla|cfg|ini|txt|c|cc|cpp|h|hpp|rb|java|kt|sql|html|css|plist)):\\d+(?:[–—-]\\d+)?")
const REPO_ACCESS_RE = /(?:could not resolve to a repository|(?:remote|fatal|gh|graphql|error):\s*(?:repository\b[^\n]*\bnot found|[^\n]*\brepository not found)|could not read username|resource not accessible by integration|permission denied\s*\(publickey\)|permission denied to\s+\S+|(?:cannot|could not|unable to)\s+(?:read|access)\s+(?:the\s+)?(?:repo(?:sitory)?|origin\b|github\b))/i
const TRANSIENT_NET_RE = /\b(?:timed?\s+out|timeout|connection\s+(?:refused|reset|closed)|econnreset|etimedout|rate\s+limit|too\s+many\s+requests|abuse\s+detection|http\s*(?:429|50[0234]))\b/i
const FIX_TARGET_EVS = new Set(["fix", "fix_sent", "fix_resent", "fix_idle", "fix_skipped_owned", "owner_grace_expired", "round_cap", "round_cap_extended", "gate_cap_waived", "repo_access_blocked", "recut"])
const FIX_PR_OPT_EVS = new Set([...FIX_TARGET_EVS, "repo_access_alert_failed", "conflict_sent", "resend", "background_wake_resend"])
const FIX_WORDS = ["fix", "round_cap", "repo_access", "recut", "owner_grace"] as const
const VERDICT_EVS = new Set(["gate", "gate_verdict", "review"]), MERGED_EVS = new Set(["merged", "merged_outside_lane", "partial_merged"]), SEVS = new Set(["critical", "major", "minor"])
const FLAG_EVS = new Set(["gate_cap_waived", "round_cap_extended", "recut", "repo_access_blocked", "fix_skipped_owned", "fix_idle"])
const HEAD_EVS = new Set([...FIX_PR_OPT_EVS, ...VERDICT_EVS, ...MERGED_EVS, "gate_queued", "gate_finding", "gate_skipped", "enqueued", "attempt_started", "launched", "prereview_findings", "prereview_queued", "prereview_skipped", "scope_checked", "scope_to_builder", "proof_run", "merge_intent", "merge_held", "merge_hold"])

export const FixActionSchema = Schema.Literals(["wait", "send-fix", "give-up"])
export type FixAction = typeof FixActionSchema.Type
export interface FixUnknown { readonly index: number | null; readonly event: string | null; readonly reason: string | null }
export const FixDecisionSchema = Schema.Struct({
  action: FixActionSchema, reason: Schema.String, brief: Schema.NullOr(Schema.String), head: Schema.NullOr(Schema.String), rounds: Schema.Int,
  findings: Schema.Array(Schema.Record(Schema.String, Schema.Unknown)),
  unknown: Schema.Array(Schema.Struct({ index: Schema.NullOr(Schema.Int), event: Schema.NullOr(Schema.String), reason: Schema.NullOr(Schema.String) }))
})
export type FixDecision = typeof FixDecisionSchema.Type
export interface FixPrTarget { readonly repo: string; readonly pr?: number; readonly number?: number; readonly head?: string | null; readonly headRefOid?: string | null; readonly base?: string | null; readonly baseRefName?: string | null; readonly labels?: Iterable<unknown> | null; readonly build?: string | null; readonly owned?: boolean; readonly state?: string | null; readonly round_cap?: number | null; readonly cap?: number | null; readonly builder_thread?: string | null; readonly builder_models?: Iterable<string> | null }
export interface FixStateInput { readonly events?: Iterable<unknown>; readonly rows?: Iterable<unknown>; readonly prs?: Readonly<Record<string, UnknownRecord>>; readonly round_cap?: number | null; readonly cap?: number | null }
export interface FixDecideOptions { readonly uiVisual?: boolean }

const s = (v: unknown): string | null => (typeof v === "string" && v.trim().length > 0 ? v : null)
const asItem = (v: unknown): number | string | null => (typeof v === "number" ? asInt(v, Number.MIN_SAFE_INTEGER) : s(v))
const fpath = (f: UnknownRecord): string | null => s(f.path) ?? (Array.isArray(f.paths) && f.paths.length > 0 ? String(f.paths[0]) : null)

function extractEvents(state: unknown): readonly [Array<unknown>, UnknownRecord | null, boolean] {
  if (isRecord(state)) {
    for (const k of ["events", "rows"] as const) if (isSeq(state[k])) return [Array.from(state[k] as Iterable<unknown>), state, true]
    return [[], state, false]
  }
  return isSeq(state) ? [Array.from(state), null, true] : [[], null, false]
}

interface ParsedPr { readonly repo: string; readonly pr: number; readonly head: string | null; readonly base?: string | null; readonly labels?: unknown; readonly build?: string | null; readonly owned?: boolean; readonly state?: string | null; readonly round_cap?: number | null; readonly builder_thread?: string | null; readonly builder_models?: ReadonlyArray<string> }
function parsePr(pr: unknown): ParsedPr | null {
  if (typeof pr === "string") { const m = PR_REF_RE.exec(pr.trim()); return m?.[1] && m[2] ? { repo: m[1], pr: Number.parseInt(m[2], 10), head: m[3] ?? null } : null }
  if (Array.isArray(pr) && (pr.length === 2 || pr.length === 3)) {
    const repo = s(pr[0]), num = asPosInt(pr[1]), h = pr.length === 3 && pr[2] !== null && pr[2] !== undefined ? s(pr[2]) : null
    return repo?.includes("/") && num !== null && (pr.length === 2 || pr[2] == null || h !== null) ? { repo, pr: num, head: h } : null
  }
  if (!isRecord(pr)) return null
  const repo = s(pr.repo), num = asPosInt(hasOwn(pr, "pr") ? pr.pr : pr.number); if (!repo?.includes("/") || num === null) return null
  const builder_models = isSeq(pr.builder_models) ? Array.from(pr.builder_models).filter((m): m is string => typeof m === "string") : []
  return { repo, pr: num, head: s(pr.head || pr.headRefOid), base: s(pr.base || pr.baseRefName), labels: pr.labels, build: s(pr.build), owned: Boolean(pr.owned), state: (s(pr.state) ?? "").toUpperCase() || null, round_cap: asPosInt(pr.round_cap ?? pr.cap), builder_thread: s(pr.builder_thread), builder_models }
}

function parseReplyFindings(reply: string): readonly [Array<UnknownRecord>, boolean] {
  const matches = Array.from(reply.matchAll(JSON_BLOCK_RE), (m) => m[1] ?? "")
  for (let i = matches.length - 1; i >= 0; i -= 1) {
    try {
      const p = JSON.parse(matches[i]!)
      if (isRecord(p) && (p.verdict === "PASS" || p.verdict === "FAIL") && Array.isArray(p.findings) && p.findings.every((f) => isRecord(f) && typeof f.severity === "string" && typeof f.path === "string" && typeof f.text === "string")) {
        return [p.findings.map((f) => ({ ...(f as UnknownRecord) })), true]
      }
    } catch { /* ignore */ }
  }
  const out: Array<UnknownRecord> = []
  for (const m of reply.matchAll(FINDING_LINE_RE)) if (m[1] && m[2] && m[3] !== undefined && m[4] !== undefined) out.push({ severity: m[1].toLowerCase(), path: m[2], line: Number.parseInt(m[3], 10), text: m[4].trim() })
  return [out, false]
}

function mergeFindings(itemized: Iterable<UnknownRecord>, fromReply: Iterable<UnknownRecord>): Array<UnknownRecord> {
  const merged: Array<UnknownRecord> = [], seen = new Set<string>()
  for (const f of [...itemized, ...fromReply]) {
    const key = JSON.stringify([f.severity ?? null, fpath(f), asInt(f.line, Number.MIN_SAFE_INTEGER), String(f.text ?? "").trim().toLowerCase().replace(/\s+/g, " ")])
    if (!seen.has(key)) { seen.add(key); merged.push(f) }
  }
  return merged
}

function noOpenInReply(reply: string, head: string, findings: ReadonlyArray<UnknownRecord>, structured: boolean): boolean {
  const lines = splitLines(reply).filter((ln) => ln.trim().length > 0).map((ln) => ln.trimEnd())
  return lines.includes(`CHECK: PASS ${head}`) && !lines.some((ln) => ln.startsWith("CHECK: FAIL")) &&
    ((structured && findings.length === 0) || (lines.length >= 2 && lines[lines.length - 2] === OPEN_FINDINGS_NONE && lines[lines.length - 1] === "VERDICT: FAIL"))
}

function repoAccessTextHit(findings: ReadonlyArray<UnknownRecord>, reply: string | null): boolean {
  const joined = (findings.length > 0 ? findings.map((f) => String(f.text ?? "")) : reply ? [reply] : []).filter((t) => t.trim().length > 0).join("\n")
  return joined.length > 0 && !CODE_LOC_RE.test(joined) && !TRANSIENT_NET_RE.test(joined) && !findings.some((f) => Boolean(f.path) && Boolean(f.line)) && REPO_ACCESS_RE.test(joined)
}

function shapeError(raw: unknown): readonly [string | null, UnknownRecord, string | null] {
  if (!isRecord(raw)) return [null, {}, "not_a_mapping"]
  const ev = s(raw.event); if (!ev) return [null, {}, "missing_event"]
  if (raw.data !== undefined && raw.data !== null && !isRecord(raw.data)) return [ev, {}, "bad_data"]
  const d: UnknownRecord = isRecord(raw.data) ? raw.data : {}, sev = d.severity
  let err: string | null = null
  if (raw.item !== undefined && raw.item !== null && asItem(raw.item) === null) err = "bad_item"
  else if (!KNOWN_EVENTS.has(ev)) err = FIX_WORDS.some((w) => ev.includes(w)) ? "unknown_fix_event" : "unknown_event"
  else if (ev === "gate_finding" && sev !== undefined && sev !== null && (typeof sev !== "string" || !SEVS.has(sev))) err = "bad_finding_severity"
  else if (ev === "gate_finding" && ((d.text != null && typeof d.text !== "string") || (d.paths != null && !Array.isArray(d.paths)))) err = "bad_finding_payload"
  else if (ev === "round_cap" && d.reviews != null && asPosInt(d.reviews) === null) err = "bad_round_cap_payload"
  else if ((FIX_TARGET_EVS.has(ev) && (s(raw.repo) === null || asPosInt(raw.pr) === null)) || (FIX_PR_OPT_EVS.has(ev) && raw.pr != null && asPosInt(raw.pr) === null)) err = "bad_fix_target"
  return [ev, d, err]
}

function statePrHead(meta: UnknownRecord | null, repo: string, prNum: number): string | null {
  const prs = meta && isRecord(meta.prs) ? meta.prs : null, row = prs ? prs[`${repo}#${prNum}`] : null
  return isRecord(row) ? s(row.head || row.headRefOid) : null
}

function formatBrief(repo: string, prNum: number, head: string, rounds: number, cap: number, reason: string, blocking: ReadonlyArray<UnknownRecord>, reply: string | null, failClass: string | null): string {
  const header = `Fixer brief for ${repo}#${prNum} at ${head} (round ${rounds}/${cap}, reason: ${reason}).\nFix every critical and major finding below (skip minors), run the repo check, push, and update \`Builder check: PASS <new head>\` in the PR body.`
  const parts = blocking.map((f, i) => {
    const p = fpath(f), ln = asInt(f.line, Number.MIN_SAFE_INTEGER), loc = p && ln !== null ? ` ${p}:${ln}` : p ? ` ${p}` : "", fw = s(f.fixed_when) ? ` (fixed when: ${s(f.fixed_when)})` : ""
    return `${i + 1}. [${f.severity || "finding"}]${loc} ${String(f.text || "").trim()}${fw}`.trim()
  })
  const body = parts.length > 0 ? parts.join("\n") : reply ? reply.trim() : `Gate returned FAIL (class: ${failClass || "unknown"}); no itemized gate_finding rows recorded.`
  return `${header}\n\n${body.slice(-BRIEF_LIMIT)}`
}

interface FixAttempt { status: string; resend: boolean; head: string; item: number | string | null; att: string | null }
export function decide(state: Iterable<unknown> | FixStateInput, pr: string | readonly [string, number] | readonly [string, number, string | null] | FixPrTarget, opts?: FixDecideOptions): FixDecision {
  const uiVisual = opts?.uiVisual ?? false
  const [events, meta, stateOk] = extractEvents(state)
  if (!stateOk) return { action: "wait", reason: "invalid_state", brief: null, head: null, rounds: 0, findings: [], unknown: [] }
  const target = parsePr(pr)
  if (!target) return { action: "wait", reason: "invalid_pr", brief: null, head: null, rounds: 0, findings: [], unknown: [] }
  const { repo, pr: prNum } = target, cap = target.round_cap || (meta ? asPosInt(hasOwn(meta, "round_cap") ? meta.round_cap : meta.cap) : null) || GATE_ROUND_CAP
  const unk: Array<FixUnknown> = [], safeEvents: Array<unknown> = [], safeIdxMap: Array<number> = []
  let latestHead: string | null = null, prMerged = false, roundCapFloor = 0
  const failedHeads = new Set<string>(), flags = new Map<string, Set<string>>(), headFindings = new Map<string, Array<UnknownRecord>>(), headVerdict = new Map<string, readonly [string | null, string | null]>()
  const attempts = new Map<string, Array<FixAttempt>>(), byItem = new Map<number | string, FixAttempt>(), byThread = new Map<string, FixAttempt>(), byAtt = new Map<string, FixAttempt>()

  const registerAttempt = (h: string, item: number | string | null, thr: string | null, att: string | null, isResend: boolean) => {
    const cand = att !== null ? byAtt.get(att) : undefined, tCand = thr !== null ? byThread.get(thr) : undefined
    let rec = item !== null ? (byItem.get(item) ?? (cand && cand.item === null && cand.head === h ? cand : undefined)) : att !== null ? cand : (tCand?.status === "active" && tCand.head === h ? tCand : undefined)
    if (!rec) { rec = { status: "active", resend: isResend, head: h, item, att }; const l = attempts.get(h) ?? []; l.push(rec); attempts.set(h, l) }
    else { rec.resend ||= isResend; rec.item ??= item; rec.att ??= att }
    if (item !== null) byItem.set(item, rec); if (att !== null) byAtt.set(att, rec); if (thr !== null) byThread.set(thr, rec)
  }
  const markAttempt = (status: string, item: number | string | null, thr: string | null, att: string | null, fb: string | null) => {
    const rec = item !== null ? byItem.get(item) : att !== null ? byAtt.get(att) : thr !== null ? byThread.get(thr) : fb ? [...(attempts.get(fb) ?? [])].reverse().find((a) => a.status === "active") : undefined
    if (rec && (status === "dropped" || rec.status === "active")) rec.status = status
  }

  for (let idx = 0; idx < events.length; idx += 1) {
    const raw = events[idx], [ev, d, err] = shapeError(raw)
    if (err !== null || ev === null) { unk.push({ index: idx, event: ev, reason: err }); continue }
    safeEvents.push(raw); safeIdxMap.push(idx)
    const row = raw as UnknownRecord, rRepo = row.repo, rPr = asPosInt(row.pr), rHead = s(row.head), thr = s(row.thread), item = asItem(row.item), att = s(row.attempt), kind = row.kind, samePr = rRepo === repo && rPr === prNum
    if (samePr && rHead && HEAD_EVS.has(ev)) latestHead = rHead
    if (ev === "dropped" || ev === "attempt_ended" || ev === "job_ended" || ev === "thread_ended") { markAttempt(ev === "dropped" ? "dropped" : "ended", item, thr, att, samePr && (kind === "fix" || kind === "continue") ? rHead : null); continue }
    if (!samePr) continue
    if (MERGED_EVS.has(ev)) prMerged = true
    else if (FLAG_EVS.has(ev) && rHead) { const set = flags.get(ev) ?? new Set<string>(); set.add(rHead); flags.set(ev, set) }
    else if (ev === "owner_grace_expired" && rHead) flags.get("fix_skipped_owned")?.delete(rHead)
    else if (ev === "round_cap") { const rc = asPosInt(d.reviews); if (rc !== null && rc > roundCapFloor) roundCapFloor = rc }
    else if (ev === "gate_finding" && rHead) {
      const list = headFindings.get(rHead) ?? []
      list.push({ severity: d.severity ?? null, path: s(d.path), paths: Array.isArray(d.paths) ? [...d.paths] : [], line: asInt(d.line, Number.MIN_SAFE_INTEGER), text: String(d.text || ""), fixed_when: s(d.fixed_when), mode: s(d.mode) })
      headFindings.set(rHead, list)
    } else if (VERDICT_EVS.has(ev) && kind !== "prereview" && rHead) {
      const reply = (["reply", "text", "lines"] as const).map((f) => (typeof d[f] === "string" ? (d[f] as string) : null)).find((v) => v !== null) ?? null
      const failCls = s(d.class), parsed = reply !== null ? gate.parseReply(reply, rHead, { uiVisual }) : null
      if (parsed === "FAIL" || (d.verdict === "FAIL" && parsed !== "PASS" && failCls !== "minor_only")) failedHeads.add(rHead)
      headVerdict.set(rHead, [reply, failCls])
    } else if ((ev === "fix" || ev === "fix_sent" || ev === "fix_resent") && rHead) {
      const isResend = ev === "fix_resent" || (ev === "fix" && (d.reason === "idle_resend" || d.resend === true || d.suffix === "resend"))
      if (!isResend) failedHeads.add(rHead)
      registerAttempt(rHead, item, thr, att, isResend)
    } else if ((ev === "enqueued" || ev === "attempt_started" || ev === "launched") && rHead && (kind === "fix" || (kind === "continue" && d.suffix === "resend"))) {
      registerAttempt(rHead, item, thr, att, kind === "continue" && d.suffix === "resend")
    }
  }

  const head = target.head || statePrHead(meta, repo, prNum) || latestHead
  if (!head) return { action: "wait", reason: "no_head", brief: null, head: null, rounds: Math.max(failedHeads.size, roundCapFloor), findings: [], unknown: unk }
  const gateDec = gate.decide(safeEvents, repo, prNum, head, { base: target.base ?? null, builderThread: target.builder_thread ?? null, builderModels: target.builder_models ?? [], uiVisual })
  const seenIdx = new Set(unk.map((u) => u.index))
  for (const u of gateDec.unknown) {
    const mapped = typeof u.index === "number" && u.index >= 0 && u.index < safeIdxMap.length ? safeIdxMap[u.index]! : u.index
    if (!seenIdx.has(mapped)) { seenIdx.add(mapped); unk.push({ ...u, index: mapped }) }
  }
  const unkSorted = [...unk].sort((a, b) => (a.index ?? -1) - (b.index ?? -1))
  if (gateDec.verdict === "FAIL") failedHeads.add(head)

  const evalHead = (h: string): readonly [Array<UnknownRecord>, string | null, string | null, boolean, boolean] => {
    const [rep, fcls] = headVerdict.get(h) ?? [null, null], [rfs, rstruct] = rep ? parseReplyFindings(rep) : [[], false], comb = mergeFindings(headFindings.get(h) ?? [], rfs)
    return [comb, rep, fcls, comb.length > 0 && comb.every((f) => f.severity === "minor"), Boolean(rep && comb.length === 0 && noOpenInReply(rep, h, rfs, rstruct))]
  }
  let effectiveFailed = 0; for (const h of failedHeads) { const [, , , isMinor, noOpen] = evalHead(h); if (!isMinor && !noOpen) effectiveFailed += 1 }
  const rounds = Math.max(effectiveFailed, roundCapFloor)
  const ret = (action: FixAction, reason: string, findings: ReadonlyArray<UnknownRecord> = [], brief: string | null = null): FixDecision => ({ action, reason, brief, head, rounds, findings, unknown: unkSorted })

  if (target.state === "CLOSED") return ret("wait", "pr_closed")
  if (target.state === "MERGED" || prMerged) return ret("wait", "pr_merged")
  if (gateDec.verdict === "PASS" || gateDec.verdict === "running" || gateDec.verdict === "SPLIT") {
    return ret(gateDec.verdict === "SPLIT" ? "give-up" : "wait", { PASS: "gate_passed", running: "gate_running", SPLIT: "gate_split" }[gateDec.verdict])
  }
  const [rawFindings, reply, failClass, isMinor, noOpen] = evalHead(head)
  if (failClass === "minor_only" || isMinor) return ret("wait", "minor_only")
  if (noOpen) return ret("wait", "no_open_findings")
  if (gateDec.verdict !== "FAIL") return ret("wait", "no_verdict")

  const blocking = rawFindings.filter((f) => f.severity !== "minor")
  if (flags.get("recut")?.has(head)) return ret("give-up", "recut", blocking)
  if (flags.get("repo_access_blocked")?.has(head) || repoAccessTextHit(blocking, reply)) return ret("give-up", "repo_access_blocked", blocking)
  const hasKeepFixing = isSeq(target.labels) && Array.from(target.labels).some((x) => (isRecord(x) ? x.name : x) === KEEP_FIXING_LABEL)
  const waived = Boolean(flags.get("gate_cap_waived")?.has(head) || hasKeepFixing), extended = rounds === cap && Boolean(flags.get("round_cap_extended")?.has(head))
  if (rounds >= cap && !waived && !extended) return ret("give-up", "round_cap", blocking)
  if (flags.get("fix_skipped_owned")?.has(head) || target.build === "here" || target.owned) return ret("wait", "owned_by_live_builder", blocking)
  const headAtts = attempts.get(head) ?? []
  if (headAtts.some((a) => a.status === "active")) return ret("wait", "fix_in_flight", blocking)
  if (flags.get("fix_idle")?.has(head) || headAtts.some((a) => a.resend && (a.status === "ended" || a.status === "dropped"))) return ret("give-up", "fix_idle_exhausted", blocking)

  const reason = headAtts.some((a) => !a.resend && a.status === "ended") ? "idle_resend" : headAtts.length > 0 && headAtts.every((a) => a.status === "dropped") ? "dropped_retry" : rounds >= cap && waived ? "round_cap_waived" : rounds >= cap && extended ? "round_cap_extended" : "failed_gate"
  return ret("send-fix", reason, blocking, formatBrief(repo, prNum, head, rounds, cap, reason, blocking, reply, failClass))
}

export const decideEffect = (state: Iterable<unknown> | FixStateInput, pr: string | readonly [string, number] | readonly [string, number, string | null] | FixPrTarget, opts?: FixDecideOptions): Effect.Effect<FixDecision> => Effect.sync(() => decide(state, pr, opts))
