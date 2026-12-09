import { Effect, Schema } from "effect"
import { EVENT_KINDS } from "./events.generated"

export const KNOWN_EVENTS: ReadonlySet<string> = new Set(EVENT_KINDS)

export const UnknownShapeErrorSchema = Schema.Struct({
  index: Schema.Int,
  event: Schema.NullOr(Schema.String),
  reason: Schema.NullOr(Schema.String)
})

export type UnknownShapeError = typeof UnknownShapeErrorSchema.Type

export const GateVerdictSchema = Schema.Literals(["PASS", "FAIL", "SPLIT", "running", "none"])
export type GateVerdict = typeof GateVerdictSchema.Type

export const GateDecisionSchema = Schema.Struct({
  verdict: GateVerdictSchema,
  unknown: Schema.Array(UnknownShapeErrorSchema),
  threads: Schema.Array(Schema.String),
  rejected: Schema.Array(Schema.String)
})

export interface GateDecision {
  readonly verdict: GateVerdict
  readonly unknown: ReadonlyArray<UnknownShapeError>
  readonly threads: ReadonlyArray<string>
  readonly rejected: ReadonlyArray<string>
}

export interface ParseReplyOptions {
  readonly provides?: boolean
  readonly uiVisual?: boolean
}

export interface GateDecideOptions {
  readonly base?: string | null
  readonly builderThread?: string | null
  readonly builderModels?: Iterable<string>
  readonly uiVisual?: boolean
}

export interface GateVerdictOptions extends GateDecideOptions {
  readonly unknown?: Array<UnknownShapeError>
}

export type UnknownRecord = Record<string, unknown>

const FENCE_RE = /```.*?```/gs
const JSON_BLOCK_RE = /```json\s*(\{.*?\})\s*```/gs
const EVIDENCE_RE =
  /^[ \t]*(CHECK|PROVIDES|UI_VISUAL):[ \t]+(PASS|FAIL)\b(?:[ \t]+([0-9a-f]{40})\b)?/gm
const VERDICT_LINE_RE = /^VERDICT:\s*(PASS|FAIL)\b/
const SHA_RE = /^[0-9a-f]{40}$/

const VENDORS: ReadonlyArray<readonly [string, string]> = [
  ["claude", "anthropic"],
  ["gpt", "openai"],
  ["o3", "openai"],
  ["o4", "openai"],
  ["kimi", "moonshot"],
  ["gemini", "google"],
  ["grok", "xai"],
  ["deepseek", "deepseek"],
  ["glm", "zai"],
  ["qwen", "qwen"],
  ["minimax", "minimax"],
  ["cursor", "cursor"]
]

const VERDICT_EVS: ReadonlySet<string> = new Set(["gate", "gate_verdict", "review"])
const VERDICTS: ReadonlySet<string> = new Set(["PASS", "FAIL", "SPLIT"])
const SEVS: ReadonlySet<unknown> = new Set(["critical", "major", "minor", null])
const GATE_EVENT_WORDS = ["gate", "review", "verdict"] as const

export const isRecord = (v: unknown): v is UnknownRecord =>
  typeof v === "object" && v !== null && !Array.isArray(v)

export const asNonEmptyString = (v: unknown): string | null =>
  typeof v === "string" && v.length > 0 ? v : null

export const asPosInt = (v: unknown): number | null =>
  typeof v === "number" && Number.isInteger(v) && v > 0 ? v : null

/** Match Python str.splitlines() including single trailing terminator stripping. */
export const splitLines = (s: string): Array<string> => {
  if (s.length === 0) return []
  const trimmed = s.endsWith("\r\n")
    ? s.slice(0, -2)
    : s.endsWith("\n") || s.endsWith("\r")
      ? s.slice(0, -1)
      : s
  return trimmed.split(/\r\n|\n|\r/)
}

export function vendorOf(model: unknown): string | null {
  const s = asNonEmptyString(model)
  if (!s) return null
  const low = s.trim().toLowerCase()
  if (!low) return null
  if (low.startsWith("cursor:") || low.startsWith("cursor/")) return "cursor"
  const afterSlash = low.split("/").pop() ?? ""
  const name = afterSlash.split(":")[0] ?? ""
  for (const [prefix, vendor] of VENDORS) {
    if (name.startsWith(prefix)) return vendor
  }
  return null
}

const isValidFinding = (e: unknown): e is UnknownRecord & { severity: string; path: string; text: string } => {
  if (!isRecord(e)) return false
  if (typeof e.severity !== "string" || typeof e.path !== "string" || typeof e.text !== "string") {
    return false
  }
  if (!Object.prototype.hasOwnProperty.call(e, "line")) return false
  const line = e.line
  return line === null || (typeof line === "number" && Number.isInteger(line))
}

export function parseReply(
  reply: string,
  head: string,
  opts?: ParseReplyOptions
): "PASS" | "FAIL" | "CONFLICT" | null {
  const provides = opts?.provides ?? true
  const uiVisual = opts?.uiVisual ?? false
  if (typeof reply !== "string" || !head) return null

  const nonempty = splitLines(reply).filter((ln) => ln.trim().length > 0)
  const lastLine = nonempty.length > 0 ? nonempty[nonempty.length - 1] : undefined
  const m = lastLine !== undefined ? VERDICT_LINE_RE.exec(lastLine.replace(/[*`_]/g, "")) : null
  const terminal = m?.[1] ?? null

  const jsonMatches = Array.from(reply.matchAll(JSON_BLOCK_RE), (match) => match[1] ?? "")
  let block: (UnknownRecord & { verdict: string; findings: Array<UnknownRecord & { severity: string }> }) | null = null
  for (let i = jsonMatches.length - 1; i >= 0; i -= 1) {
    const raw = jsonMatches[i]
    if (raw === undefined) continue
    let parsed: unknown
    try {
      parsed = JSON.parse(raw)
    } catch {
      continue
    }
    if (
      isRecord(parsed) &&
      (parsed.verdict === "PASS" || parsed.verdict === "FAIL") &&
      Array.isArray(parsed.findings) &&
      parsed.findings.every(isValidFinding)
    ) {
      block = parsed as UnknownRecord & {
        verdict: string
        findings: Array<UnknownRecord & { severity: string }>
      }
      break
    }
  }

  const lines = splitLines(reply.replace(FENCE_RE, "\n")).map((ln) => ln.trimEnd())
  const plain = lines.map((ln) => ln.replace(/[*`]|(?<!\w)_|_(?!\w)/g, ""))

  const statuses: Array<readonly [string, string]> = []
  const statusKeys = new Set<string>()
  for (const match of plain.join("\n").matchAll(EVIDENCE_RE)) {
    const tag = match[1]
    const status = match[2]
    const sha = match[3]
    if (tag && status && (!sha || sha === head)) {
      const key = `${tag}:${status}`
      if (!statusKeys.has(key)) {
        statusKeys.add(key)
        statuses.push([tag, status])
      }
    }
  }

  const findings = block !== null ? [...block.findings] : []
  const outcome =
    block !== null
      ? terminal === null || terminal === String(block.verdict)
        ? String(block.verdict)
        : "CONFLICT"
      : terminal

  if (
    outcome === "CONFLICT" ||
    ((outcome === "PASS" || outcome === "FAIL") &&
      statuses.some(
        ([t, s]) => s === "FAIL" && (outcome === "PASS" || statusKeys.has(`${t}:PASS`))
      ))
  ) {
    return "CONFLICT"
  }

  const chk = `CHECK: PASS ${head}`
  const prv = `PROVIDES: PASS ${head}`
  const uiv = `UI_VISUAL: PASS ${head}`

  const onlyMinor =
    terminal === "FAIL" &&
    block !== null &&
    findings.length > 0 &&
    findings.every((f) => f.severity === "minor") &&
    plain.includes(chk) &&
    (!provides || plain.includes(prv)) &&
    (!uiVisual || plain.includes(uiv)) &&
    !statuses.some(([, s]) => s === "FAIL")

  if (
    onlyMinor ||
    (terminal === "PASS" &&
      lines.includes(chk) &&
      (!provides || lines.includes(prv)) &&
      (!uiVisual || lines.includes(uiv)))
  ) {
    return "PASS"
  }
  return terminal === "FAIL" ? "FAIL" : null
}

const baseOk = (
  want: string | null | undefined,
  out: string,
  d: UnknownRecord,
  tb: readonly [string | null, string | null]
): boolean => {
  if (!want) return true
  if (SHA_RE.test(want)) {
    const candidate = d.base_sha || tb[1] || d.base || tb[0] || null
    return candidate === want
  }
  const evBase = d.base || tb[0] || null
  return out === "PASS" ? evBase === want : evBase === null || evBase === want
}

const asNum = (v: unknown): number | null =>
  typeof v === "number" && Number.isFinite(v) ? v : null

const trackHealth = (
  raw: UnknownRecord,
  d: UnknownRecord,
  overloaded: Map<string, boolean>
): void => {
  const rn = asNonEmptyString(d.runner) ?? asNonEmptyString(raw.runner) ?? asNonEmptyString(raw.actor) ?? ""
  let ov = d.overloaded === true || d.over_admission === true
  const ld = Object.prototype.hasOwnProperty.call(d, "load") ? asNum(d.load) : asNum(d.load1)
  let adm: number | null = null
  for (const k of ["admission_load", "admission_line", "admission_threshold", "max_load"] as const) {
    const candidate = asNum(d[k])
    if (candidate !== null) {
      adm = candidate
      break
    }
  }
  if (adm === null) {
    const cpus = asNum(d.cpus)
    if (cpus !== null && cpus > 0) adm = 2.0 * cpus
  }
  if (ld !== null && adm !== null && ld > adm) ov = true
  overloaded.set(rn, ov)
}

const isLoadTimeout = (
  raw: UnknownRecord,
  d: UnknownRecord,
  overloaded: ReadonlyMap<string, boolean>
): boolean => {
  const vals: Array<string> = []
  for (const v of [raw.outcome, d.outcome, d.status, d.verdict, d.reason]) {
    if (typeof v === "string") vals.push(v.trim().toLowerCase())
  }
  if (vals.includes("load_timeout")) return true
  if (!vals.some((v) => v === "timed_out" || v === "timeout")) return false
  const rn = asNonEmptyString(d.runner) ?? asNonEmptyString(raw.runner)
  const anyOver = Array.from(overloaded.values()).some(Boolean)
  return Boolean(
    d.overload === true ||
      d.overloaded === true ||
      raw.overload === true ||
      raw.overloaded === true ||
      (rn ? overloaded.get(rn) === true : anyOver)
  )
}

export function shapeError(
  raw: unknown
): readonly [string | null, UnknownRecord, string | null] {
  if (!isRecord(raw)) return [null, {}, "not_a_mapping"]
  const ev = asNonEmptyString(raw.event)
  if (ev === null) return [null, {}, "missing_event"]
  const data = raw.data
  if (data !== undefined && data !== null && !isRecord(data)) {
    return [ev, {}, "bad_data"]
  }
  const d: UnknownRecord = isRecord(data) ? data : {}
  const sev = d.severity === undefined ? null : d.severity
  const err =
    GATE_EVENT_WORDS.some((w) => ev.includes(w)) && !KNOWN_EVENTS.has(ev)
      ? "unknown_gate_event"
      : ev === "gate_finding" && !SEVS.has(sev)
        ? "bad_finding_severity"
        : ev === "prereview_findings" &&
            Object.prototype.hasOwnProperty.call(d, "findings") &&
            typeof d.findings !== "string" &&
            !Array.isArray(d.findings)
          ? "bad_prereview_findings"
          : null
  return [ev, d, err]
}

const encodeKey = (tag: "i" | "a" | "t" | "u", val: unknown): string => {
  if (typeof val === "string") return `${tag}:s:${val}`
  if (typeof val === "number") return `${tag}:n:${val}`
  if (typeof val === "boolean") return `${tag}:b:${val}`
  return `${tag}:j:${JSON.stringify(val)}`
}

export function decide(
  events: Iterable<unknown>,
  repo: string,
  pr: number,
  head: string,
  opts?: GateDecideOptions
): GateDecision {
  if (!asNonEmptyString(repo) || asPosInt(pr) === null || !asNonEmptyString(head)) {
    return { verdict: "none", unknown: [], threads: [], rejected: [] }
  }

  const base = opts?.base ?? null
  const uiVisual = opts?.uiVisual ?? false
  const attPre = `gate:${repo}#${pr}:${head}`
  const unk: Array<UnknownShapeError> = []
  const rej: Array<string> = []
  const outs: Array<string> = []
  const thrs: Array<string> = []

  const bt = new Set<string>()
  const initBt = asNonEmptyString(opts?.builderThread)
  if (initBt) bt.add(initBt)

  const bm = new Set<string>()
  if (opts?.builderModels) {
    for (const m of opts.builderModels) {
      const sm = asNonEmptyString(m)
      if (sm) bm.add(sm)
    }
  }

  const tm = new Map<string, string>()
  const tb = new Map<string, readonly [string | null, string | null]>()
  const itemAtt = new Map<unknown, string>()
  const active = new Set<string>()
  const idxMap = new Map<string, Set<string>>()
  const overloaded = new Map<string, boolean>()

  const track = (
    key: string | null,
    item: unknown,
    att: string | null,
    thr: string | null
  ): void => {
    for (const [tag, val] of [
      ["i", item],
      ["a", att],
      ["t", thr]
    ] as const) {
      if (val !== null && val !== undefined && val !== "") {
        const tagKey = encodeKey(tag, val)
        if (key === null) {
          const existing = idxMap.get(tagKey)
          if (existing) {
            for (const k of existing) active.delete(k)
          }
        } else {
          let existing = idxMap.get(tagKey)
          if (!existing) {
            existing = new Set<string>()
            idxMap.set(tagKey, existing)
          }
          existing.add(key)
        }
      }
    }
    if (key !== null) active.add(key)
  }

  let idx = -1
  for (const raw of events) {
    idx += 1
    const [ev, d, err] = shapeError(raw)
    if (err !== null || ev === null) {
      unk.push({ index: idx, event: ev, reason: err })
      continue
    }
    const row = raw as UnknownRecord
    const rRepo = row.repo
    const rPr = row.pr
    const rHead = row.head
    const thr = asNonEmptyString(row.thread)
    const item = row.item === undefined ? null : row.item
    const att = asNonEmptyString(row.attempt)
    const kind = row.kind

    const samePr = rRepo === repo && asPosInt(rPr) === pr
    const same = samePr && rHead === head
    const effAtt = att ?? (item !== null ? (itemAtt.get(item) ?? null) : null)
    if (item !== null && att) itemAtt.set(item, att)
    if (ev === "runner_health") {
      trackHealth(row, d, overloaded)
      continue
    }
    if (isLoadTimeout(row, d, overloaded)) {
      track(null, item, effAtt, thr)
      continue
    }

    if (ev === "launched" || ev === "attempt_started") {
      const rawModel = asNonEmptyString(row.model)
      if (thr && rawModel) tm.set(thr, rawModel)
      if (thr && (d.base || d.base_sha)) {
        tb.set(thr, [asNonEmptyString(d.base), asNonEmptyString(d.base_sha)])
      }
      if (samePr && (kind === "build" || kind === "fix" || kind === "continue")) {
        if (thr) bt.add(thr)
        if (same && rawModel) bm.add(rawModel)
      }
    }

    const rowBaseOk = !base || !d.base || d.base === base
    const attOk = att !== null && (att === attPre || att.startsWith(`${attPre}:`))

    if (
      ((ev === "gate_queued" && same) ||
        ((ev === "attempt_started" || ev === "activity_started") &&
          ((same && kind === "gate") || attOk))) &&
      rowBaseOk
    ) {
      const key =
        item !== null
          ? encodeKey("i", item)
          : att
            ? encodeKey("a", att)
            : encodeKey("u", idx)
      track(key, item, effAtt, thr)
    } else if (ev === "launched" && same && kind === "gate") {
      track(null, item, effAtt, null)
      if (rowBaseOk) {
        const key = thr
          ? encodeKey("t", thr)
          : item !== null
            ? encodeKey("i", item)
            : encodeKey("u", idx)
        track(key, item, effAtt, thr)
      }
    } else if (ev === "attempt_ended" || ev === "job_ended" || ev === "activity_ended") {
      track(null, item, effAtt, thr)
    } else if ((VERDICT_EVS.has(ev) || ev === "gate_finding") && kind !== "prereview") {
      if (!asNonEmptyString(rRepo) || asPosInt(rPr) === null || !asNonEmptyString(rHead)) {
        unk.push({ index: idx, event: ev, reason: "bad_verdict_target" })
        continue
      }
      if (!same) continue

      let out: string | null = null
      if (ev === "gate_finding") {
        const sev = d.severity
        const txt = d.text
        const parsed =
          (sev === undefined || sev === null) && typeof txt === "string"
            ? parseReply(txt, head, { uiVisual })
            : null
        out =
          sev === "critical" || sev === "major"
            ? "FAIL"
            : parsed === "CONFLICT"
              ? "SPLIT"
              : parsed === "FAIL"
                ? "FAIL"
                : null
      } else {
        let reply: unknown = undefined
        for (const field of ["reply", "text", "lines"] as const) {
          if (
            Object.prototype.hasOwnProperty.call(d, field) &&
            d[field] !== undefined &&
            d[field] !== null
          ) {
            reply = d[field]
            break
          }
        }
        const decl = d.verdict
        if (
          (reply !== undefined && typeof reply !== "string") ||
          (decl !== undefined &&
            decl !== null &&
            (typeof decl !== "string" || !VERDICTS.has(decl))) ||
          (reply === undefined && (decl === undefined || decl === null))
        ) {
          unk.push({ index: idx, event: ev, reason: "bad_verdict_payload" })
          continue
        }
        const parsed = typeof reply === "string" ? parseReply(reply, head, { uiVisual }) : null
        out = parsed === "CONFLICT" ? "SPLIT" : parsed
      }

      if (out === null) continue
      const threadBase: readonly [string | null, string | null] = thr
        ? (tb.get(thr) ?? [null, null])
        : [null, null]
      if (!baseOk(base, out, d, threadBase)) {
        rej.push("base_mismatch")
        continue
      }

      const evBt = new Set(bt)
      const dBt = asNonEmptyString(d.builder_thread)
      if (dBt) evBt.add(dBt)

      const evBm = new Set(bm)
      const dBm = asNonEmptyString(d.builder_model)
      if (dBm) evBm.add(dBm)
      if (Array.isArray(d.builder_models)) {
        for (const m of d.builder_models) {
          const sm = asNonEmptyString(m)
          if (sm) evBm.add(sm)
        }
      }

      const rvs = new Set<string>()
      for (const candidate of [d.reviewer_model, row.model, thr ? tm.get(thr) : null]) {
        const sc = asNonEmptyString(candidate)
        if (sc) {
          const v = vendorOf(sc)
          if (v !== null) rvs.add(v)
        }
      }

      const bvs = new Set<string>()
      for (const m of evBm) {
        const v = vendorOf(m)
        if (v !== null) bvs.add(v)
      }

      let hasOverlap = false
      for (const v of rvs) {
        if (bvs.has(v)) {
          hasOverlap = true
          break
        }
      }

      if (thr && evBt.has(thr)) {
        rej.push("same_thread")
      } else if (hasOverlap) {
        rej.push("same_vendor")
      } else if (out === "PASS" && bvs.size > 0 && rvs.size === 0) {
        rej.push("unknown_reviewer_vendor")
      } else {
        track(null, item, effAtt, thr)
        outs.push(out)
        if (thr && !thrs.includes(thr)) thrs.push(thr)
      }
    }
  }

  const hasPass = outs.includes("PASS")
  const hasFail = outs.includes("FAIL")
  const hasSplit = outs.includes("SPLIT")
  const finalVerdict: GateVerdict =
    hasSplit || (hasPass && hasFail)
      ? "SPLIT"
      : hasFail
        ? "FAIL"
        : hasPass
          ? active.size > 0
            ? "running"
            : "PASS"
          : active.size > 0
            ? "running"
            : "none"

  return {
    verdict: finalVerdict,
    unknown: unk,
    threads: thrs,
    rejected: rej
  }
}

export function verdict(
  events: Iterable<unknown>,
  repo: string,
  pr: number,
  head: string,
  opts?: GateVerdictOptions
): GateVerdict {
  const res = decide(events, repo, pr, head, opts)
  if (opts?.unknown) {
    opts.unknown.push(...res.unknown)
  }
  return res.verdict
}

export const decideEffect = (
  events: Iterable<unknown>,
  repo: string,
  pr: number,
  head: string,
  opts?: GateDecideOptions
): Effect.Effect<GateDecision> => Effect.sync(() => decide(events, repo, pr, head, opts))
