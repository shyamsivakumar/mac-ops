import { existsSync } from "node:fs"
import { mkdir, mkdtemp, rm, writeFile } from "node:fs/promises"
import os from "node:os"
import path from "node:path"
import { verifyReplayScenario } from "./ci"
import { JOURNAL_SCHEMA_VERSION } from "./events.generated"
import * as start from "./start"
import { openTicket, type GhFn } from "./ticket"
import { asFinite, asPosInt, expandHome, isRecord, normRow, sha256Hex, sOpt, type UnknownRecord } from "./util"

export type OutsideTriggerKind = "auto_revert" | "human_override" | "post_merge_break" | "property_violated"
export interface OutsideFailureTrigger {
  readonly kind: OutsideTriggerKind; readonly signature: string; readonly repo: string | null
  readonly pr: number | null; readonly ticket: number | null; readonly head: string | null
  readonly ts: number; readonly detail: string; readonly event: UnknownRecord
}
export interface SlicedScenario {
  readonly id: string; readonly signature: string; readonly trigger: OutsideFailureTrigger
  readonly journalEvents: ReadonlyArray<UnknownRecord>; readonly expect: UnknownRecord
}
export interface SelfHealOpenTicketInput { readonly repo: string; readonly title: string; readonly body: string; readonly labels: ReadonlyArray<string> }
export interface SelfHealOpenTicketResult { readonly ok: boolean; readonly url?: string | null; readonly ticketNumber?: number | null }
export type SelfHealOpenTicketFn = (input: SelfHealOpenTicketInput) => Promise<SelfHealOpenTicketResult>
export interface SelfHealOptions {
  readonly dryRun?: boolean; readonly scenariosDir?: string; readonly openTicketFn?: SelfHealOpenTicketFn
  readonly verifyFn?: typeof verifyReplayScenario; readonly repo?: string; readonly now?: number
  readonly silent?: boolean; readonly cwd?: string; readonly ghFn?: GhFn
}
export interface SelfHealCapturedEntry {
  readonly id: string; readonly signature: string; readonly trigger: OutsideTriggerKind; readonly scenarioDir: string
  readonly redDetail: string; readonly ticketNumber: number | null; readonly ticketUrl: string | null; readonly event: UnknownRecord
}
export interface SelfHealDroppedEntry { readonly id: string; readonly signature: string; readonly trigger: OutsideTriggerKind; readonly detail: string }
export interface SelfHealResult {
  readonly triggers: ReadonlyArray<OutsideFailureTrigger>; readonly captured: ReadonlyArray<SelfHealCapturedEntry>
  readonly droppedGreen: ReadonlyArray<SelfHealDroppedEntry>; readonly skippedDuplicate: ReadonlyArray<string>
  readonly events: ReadonlyArray<UnknownRecord>
}

export function resolveDefaultScenariosDir(): string {
  const envDir = sOpt(process.env.COORD_SELFHEAL_DIR)
  return envDir ? path.resolve(expandHome(envDir)) : path.join(os.homedir(), ".local", "state", "coordinator", "selfheal-pending")
}
export const DEFAULT_SCENARIOS_DIR = resolveDefaultScenariosDir()

const DEFAULT_TICKET_REPO = "shyamsivakumar/mac-ops"
const OVERRIDE_LABEL_MODES = new Set(["false_positive", "ignore", "ignored", "override", "overridden", "drop", "dropped", "waive", "waived", "wrong", "invalid"])
const HOLD_OVERRIDE_ANSWERS = new Set(["merge", "override", "force_merge", "waive", "ignore_hold", "merge_anyway", "allow", "approve"])
const VERDICT_OVERRIDE_ANSWERS = new Set(["override", "reject", "reject_verdict", "hold", "fail", "revert"])
const EXCLUDED_SLICE_EVENTS = new Set(["auto_revert", "property_violated", "property_healed", "fix_ticket_opened", "verify_fix_result", "tick_ended", "runner_health"])
const POST_MERGE_CUTOFF_EVENTS = new Set(["merged", "merged_outside_lane", "merge_intent", "ticket_closed"])
const evRecord = (raw: unknown): UnknownRecord | null => (isRecord(raw) && typeof raw.event === "string" ? raw : null)
const evData = (ev: UnknownRecord): UnknownRecord => (isRecord(ev.data) ? ev.data : {})
const slugify = (text: string): string => text.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "").slice(0, 48) || "scenario"

const makeScenarioId = (kind: OutsideTriggerKind, repo: string | null, pr: number | null, ticket: number | null, sig: string): string => {
  const shortRepo = repo ? (repo.includes("/") ? repo.slice(repo.lastIndexOf("/") + 1) : repo) : "global"
  const numPart = pr !== null ? `pr${pr}` : ticket !== null ? `tk${ticket}` : "0"
  return `selfheal-${slugify(`${kind}-${shortRepo}-${numPart}`)}-${sha256Hex(sig).slice(0, 8)}`
}

const parseIssueNum = (url: string | null | undefined): number | null => {
  const m = url ? /\/issues\/([1-9][0-9]*)\b/.exec(url) : null
  return m?.[1] ? Number.parseInt(m[1], 10) : null
}

/** Detect outside-label failure triggers from journal events. */
export function detectOutsideFailureTriggers(events: ReadonlyArray<unknown>): Array<OutsideFailureTrigger> {
  const triggers: Array<OutsideFailureTrigger> = []
  type MergeRec = { repo: string; pr: number; head: string | null; ticket: number | null; ts: number }
  const mergedPrs = new Map<string, MergeRec>(), mergedByRepo = new Map<string, Array<MergeRec>>()
  const holdSeen = new Set<string>(), verdictSeen = new Set<string>()

  for (const raw of events) {
    const ev = evRecord(raw); if (!ev) continue
    const name = ev.event as string, d = evData(ev), repo = sOpt(ev.repo) ?? sOpt(d.repo)
    const pr = asPosInt(ev.pr) ?? asPosInt(d.pr), ticket = asPosInt(ev.ticket) ?? asPosInt(d.ticket)
    const head = sOpt(ev.head) ?? sOpt(d.head), ts = asFinite(ev.ts) ?? 0
    const pk = repo && pr !== null ? `${repo}#${pr}` : ""
    const push = (kind: OutsideTriggerKind, signature: string, detail: string, over?: Partial<OutsideFailureTrigger>) =>
      triggers.push({ kind, signature, repo, pr, ticket, head, ts, detail, event: ev, ...over })

    if ((name === "merged" || name === "merged_outside_lane") && pk) {
      const rec = { repo: repo!, pr: pr!, head, ticket, ts }
      mergedPrs.set(pk, rec)
      const list = mergedByRepo.get(repo!) ?? []; list.push(rec); mergedByRepo.set(repo!, list)
    }
    if (pk) {
      if (name === "merge_held" || name === "merge_hold" || name === "round_cap") holdSeen.add(pk)
      if ((name === "gate_verdict" || name === "gate" || name === "review") && ev.kind !== "prereview") verdictSeen.add(pk)
    }

    if (name === "auto_revert") {
      const targetPr = asPosInt(d.reverted_pr) ?? pr, mi = repo && targetPr !== null ? mergedPrs.get(`${repo}#${targetPr}`) : undefined
      const effHead = head ?? mi?.head ?? null
      push("auto_revert", `auto_revert:${repo ?? "unknown"}#${targetPr ?? 0}:${effHead ?? "none"}`, sOpt(d.reason) ?? `auto_revert on ${repo ?? "repo"}#${String(targetPr ?? "?")}`, { pr: targetPr, ticket: ticket ?? mi?.ticket ?? null, head: effHead })
    } else if (name === "pr_opened" || name === "merged") {
      const explicitRev = asPosInt(d.reverted_pr), title = sOpt(d.title)
      let titleRev: number | null = null
      if (explicitRev === null && title && /\brevert\b/i.test(title) && repo) {
        for (const m of title.matchAll(/#([1-9][0-9]*)\b/g)) { const cand = Number.parseInt(m[1]!, 10); if (mergedPrs.has(`${repo}#${cand}`)) { titleRev = cand; break } }
      }
      const revertedPr = explicitRev ?? titleRev
      if (revertedPr !== null) {
        const mi = repo ? mergedPrs.get(`${repo}#${revertedPr}`) : undefined
        push("auto_revert", `reverted_pr:${repo ?? "unknown"}#${revertedPr}`, title ?? `PR #${revertedPr} reverted`, { pr: revertedPr, ticket: mi?.ticket ?? ticket, head: mi?.head ?? head })
      }
    } else if (name === "gate_finding_label") {
      const modeOrLabel = (sOpt(d.mode) ?? sOpt(d.label) ?? "").toLowerCase(), by = (sOpt(d.by) ?? sOpt(ev.actor) ?? "").toLowerCase()
      if (d.override === true || by === "shyam" || OVERRIDE_LABEL_MODES.has(modeOrLabel)) {
        const idxPart = typeof d.finding_index === "number" ? String(d.finding_index) : "any"
        push("human_override", `human_override:gate_finding_label:${repo ?? "unknown"}#${pr ?? 0}:${head ?? "none"}:${idxPart}:${modeOrLabel || "override"}`, `gate_finding_label override (${modeOrLabel || "override"})`)
      }
    } else if ((name === "decision" || name === "decision_answered") && (sOpt(d.by) ?? sOpt(ev.actor) ?? "").toLowerCase() === "shyam") {
      const subj = sOpt(d.subject) ?? sOpt(ev.item) ?? "", ans = (sOpt(d.answer) ?? "").toLowerCase(), cat = (sOpt(d.category) ?? "").toLowerCase()
      const hasPrior = pk !== "" && (holdSeen.has(pk) || verdictSeen.has(pk)), ansOverride = HOLD_OVERRIDE_ANSWERS.has(ans) || VERDICT_OVERRIDE_ANSWERS.has(ans)
      if (d.override === true || typeof d.overrides === "string" || cat === "merge_hold" || cat === "merge_authority" || ((hasPrior || /\b(?:merge_hold|hold|verdict|gate|round_cap)\b/i.test(subj)) && ansOverride)) {
        push("human_override", `human_override:decision:${repo ?? "unknown"}#${pr ?? ticket ?? 0}:${subj || ans}`, `human decision override by shyam (${subj || ans})`)
      }
    } else if (name === "main_checked" && (d.ok === false || d.red === true || String(d.state ?? "").toLowerCase() === "red")) {
      const repoMerges = repo ? mergedByRepo.get(repo) : undefined
      const targetMerge = (pk ? mergedPrs.get(pk) : undefined) ?? (pr === null && repoMerges?.length ? repoMerges[repoMerges.length - 1] : undefined)
      if (targetMerge) {
        push("post_merge_break", `post_merge_break:main_checked:${targetMerge.repo}#${targetMerge.pr}:${targetMerge.head ?? "none"}`, sOpt(d.detail) ?? `main_checked failed after merge of ${targetMerge.repo}#${targetMerge.pr}`, { repo: targetMerge.repo, pr: targetMerge.pr, ticket: ticket ?? targetMerge.ticket, head: head ?? targetMerge.head })
      }
    } else if (name === "verify_fix_result" && String(d.status ?? "").toUpperCase() === "NOT_FIXED") {
      const mi = pk ? mergedPrs.get(pk) : undefined, effHead = head ?? mi?.head ?? null, effTicket = ticket ?? mi?.ticket ?? null
      push("post_merge_break", `post_merge_break:verify_fix_result:${repo ?? "unknown"}#${pr ?? effTicket ?? 0}:${effHead ?? "none"}`, sOpt(d.detail) ?? sOpt(d.reason) ?? "verify_fix_result NOT_FIXED", { ticket: effTicket, head: effHead })
    } else if (name === "property_violated") {
      const prop = sOpt(d.property) ?? "unknown", propSig = sOpt(d.signature) ?? sOpt(d.subject) ?? `${repo ?? "global"}#${pr ?? ticket ?? 0}`
      push("property_violated", `property_violated:${prop}:${propSig}`, `${prop} ${propSig}`)
    }
  }
  return triggers
}

const matchesTriggerTarget = (ev: UnknownRecord, trigger: OutsideFailureTrigger): boolean => {
  const evRepo = sOpt(ev.repo)
  if (trigger.repo && evRepo && evRepo !== trigger.repo) return false
  return (trigger.pr !== null && asPosInt(ev.pr) === trigger.pr) || (trigger.ticket !== null && asPosInt(ev.ticket) === trigger.ticket) || Boolean(trigger.head && sOpt(ev.head) === trigger.head)
}

/** Slice a PR/ticket's relevant journal events and construct a red-first replay expectation. */
export function slicePrScenario(events: ReadonlyArray<unknown>, trigger: OutsideFailureTrigger): SlicedScenario {
  const id = makeScenarioId(trigger.kind, trigger.repo, trigger.pr, trigger.ticket, trigger.signature)
  const matching: Array<UnknownRecord> = [], seen = new Set<string>()
  const pushUnique = (raw: unknown) => {
    const rec = evRecord(raw); if (!rec || EXCLUDED_SLICE_EVENTS.has(rec.event as string)) return
    const row = normRow(rec, asFinite(rec.ts) ?? 0, sOpt(rec.actor) ?? "self_heal")
    const key = `${String(row.ts ?? "")}|${String(row.event ?? "")}|${String(row.repo ?? "")}|${String(row.pr ?? "")}|${String(row.ticket ?? "")}|${String(row.head ?? "")}`
    if (!seen.has(key)) { seen.add(key); matching.push(row) }
  }

  for (const raw of events) {
    const rec = evRecord(raw); if (!rec || (asFinite(rec.ts) ?? 0) > trigger.ts || !matchesTriggerTarget(rec, trigger)) continue
    if (trigger.kind !== "property_violated") {
      if (trigger.kind === "human_override" && rec === trigger.event) break
      if (POST_MERGE_CUTOFF_EVENTS.has(rec.event as string) && trigger.pr !== null && asPosInt(rec.pr) === trigger.pr) break
    }
    pushUnique(rec)
  }

  if (trigger.kind === "property_violated") {
    const rawWitness = evData(trigger.event).witness
    if (Array.isArray(rawWitness)) for (const w of rawWitness) pushUnique(w)
    matching.sort((a, b) => (asFinite(a.ts) ?? 0) - (asFinite(b.ts) ?? 0))
    const hasPrTarget = matching.some((ev) => sOpt(ev.repo) !== null && asPosInt(ev.pr) !== null && sOpt(ev.head) !== null)
    const expect: UnknownRecord = hasPrTarget ? { props_ok: true } : (() => {
      const sr = start.ready({ events: matching, now: matching.reduce((m, e) => Math.max(m, asFinite(e.ts) ?? 0), 0) + 1 })
      return { props_ok: true, expected_start: { started: sr.start.map((c) => ({ repo: c.repo, ticket: c.ticket })), refused: sr.refused.map((r) => ({ repo: r.repo, ticket: r.ticket })) } }
    })()
    return { id, signature: trigger.signature, trigger, journalEvents: matching, expect }
  }

  let effRepo = trigger.repo, effPr = trigger.pr, effHead = trigger.head
  for (const ev of matching) { effRepo ??= sOpt(ev.repo); if (effPr === null) effPr = asPosInt(ev.pr); if (sOpt(ev.head)) effHead = sOpt(ev.head) }
  const targetKey = effRepo && effPr !== null && effHead ? `${effRepo}#${effPr}@${effHead}` : null
  const mustNotRule: Record<string, string> = ((): Record<string, string> => {
    if (trigger.kind === "human_override") {
      const d = evData(trigger.event)
      if (trigger.event.event === "gate_finding_label") {
        const mode = (sOpt(d.mode) ?? sOpt(d.label) ?? "").toLowerCase()
        return ["false_positive", "ignore", "ignored", "waive", "waived", "drop", "dropped"].includes(mode) ? { gate: "FAIL" } : { land: "merge" }
      }
      const ans = (sOpt(d.answer) ?? "").toLowerCase()
      if (HOLD_OVERRIDE_ANSWERS.has(ans) && !VERDICT_OVERRIDE_ANSWERS.has(ans)) return { land: "hold" }
    }
    return { land: "merge" }
  })()
  return { id, signature: trigger.signature, trigger, journalEvents: matching, expect: { must_not: targetKey ? { [targetKey]: mustNotRule } : {} } }
}

const buildFixTicketBody = (scenario: SlicedScenario, scenarioDir: string, redDetail: string): string => {
  const { trigger } = scenario, targetRef = `${trigger.repo ?? "unknown"}#${String(trigger.pr ?? trigger.ticket ?? "?")}`
  const scopeFile = trigger.kind === "property_violated" ? "coordinator/core-ts/src/props.ts" : trigger.kind === "human_override" ? "coordinator/core-ts/src/gate.ts" : "coordinator/core-ts/src/land.ts"
  const sections: Record<string, string> = {
    "Goal and why": `Fix coordinator decider gap exposed by ${trigger.kind} on ${targetRef} (${trigger.signature}) so replay scenario ${scenario.id} passes.`,
    Context: `Outside failure trigger: ${trigger.kind} (${trigger.detail})\nSignature: ${trigger.signature}\nCaptured scenario: \`${scenarioDir}\`\nRed-first gate failure: ${redDetail}`,
    "Scope and non-goals": `In:\n- \`${scopeFile}\`\n\nOut:\n- Unrelated coordinator modules\n\nSize: <= 80 code lines, 1 code file.`,
    "Design fit": `Updates existing TS decider in \`${scopeFile}\` without adding parallel pathways.`,
    "Blocked by": "None",
    "Acceptance and proof": `1. \`cd coordinator/core-ts && bun test\` passes.\n2. Copy staged scenario \`${scenarioDir}\` to \`coordinator/replay/scenarios/${scenario.id}/\` once fixed.\n3. \`verifyReplayScenario("coordinator/replay/scenarios/${scenario.id}")\` turns from RED to GREEN.\n4. \`coord check --full\` passes.`,
    "Empirical proof": `Baseline RED before fix (${scenario.id}): ${redDetail}`,
    CI: "Agent checks only via `coord check --full` (no GitHub Actions or Woodpecker workflows).",
    "Must not cause": "Must not regress existing replay scenarios or break unrelated gate/land decisions.",
    "Data/secrets and stop conditions": "No secrets or external credentials; stop if replay target schema requires human clarification.",
    "Failure behavior": "Fail closed on ambiguous or unverified state without vacuous passes.",
    Rollback: "Revert the commit fixing the decider rule.",
    Gate: "Independent gate review against origin/main with RED->GREEN replay proof.",
    Finish: "Open PR with `Refs #<issue>`, `Owner: <session>`, and `Builder check: PASS <head sha>`."
  }
  return start.DEFAULT_TEMPLATE.map((h) => `## ${h}\n${sections[h] ?? "Ok."}`).join("\n\n")
}

const hasActionableExpect = (exp: UnknownRecord): boolean => {
  const keys = Object.keys(exp)
  if (keys.length === 0) return false
  return keys.length === 1 && keys[0] === "must_not" ? isRecord(exp.must_not) && Object.keys(exp.must_not).length > 0 : true
}

/** Capture outside-label failure triggers into red-first replay scenarios with signature dedup. */
export async function runSelfHealingCapture(events: ReadonlyArray<unknown>, opts?: SelfHealOptions): Promise<SelfHealResult> {
  const dryRun = Boolean(opts?.dryRun), scenariosDir = opts?.scenariosDir ? path.resolve(opts.scenariosDir) : resolveDefaultScenariosDir()
  const verifyFn = opts?.verifyFn ?? verifyReplayScenario, ticketRepo = opts?.repo ?? DEFAULT_TICKET_REPO, effNow = opts?.now ?? Date.now() / 1000
  const existingSigs = new Set<string>()
  for (const raw of events) { const rec = evRecord(raw); if (rec?.event === "fix_ticket_opened") { const sig = sOpt(evData(rec).signature); if (sig) existingSigs.add(sig) } }

  const triggers = detectOutsideFailureTriggers(events), captured: Array<SelfHealCapturedEntry> = [], droppedGreen: Array<SelfHealDroppedEntry> = []
  const skippedDuplicate: Array<string> = [], emittedEvents: Array<UnknownRecord> = [], seenRunSigs = new Set<string>()
  const openTicketFn: SelfHealOpenTicketFn = opts?.openTicketFn ?? (async (input) => {
    const res = await openTicket({ repo: input.repo, title: input.title, body: input.body, labels: input.labels, cwd: opts?.cwd, ghFn: opts?.ghFn })
    return { ok: res.ok, url: res.url, ticketNumber: parseIssueNum(res.url) }
  })

  for (const trigger of triggers) {
    if (existingSigs.has(trigger.signature) || seenRunSigs.has(trigger.signature)) { skippedDuplicate.push(trigger.signature); continue }
    seenRunSigs.add(trigger.signature)
    const scenario = slicePrScenario(events, trigger)
    if (scenario.journalEvents.length === 0 || !hasActionableExpect(scenario.expect)) {
      if (!opts?.silent) console.log(`[self-heal] dropped empty slice ${scenario.id} (${trigger.signature})`)
      droppedGreen.push({ id: scenario.id, signature: trigger.signature, trigger: trigger.kind, detail: "empty_slice" })
      continue
    }

    const journalText = `${scenario.journalEvents.map((r) => JSON.stringify(r)).join("\n")}\n`, expectText = `${JSON.stringify(scenario.expect, null, 2)}\n`
    const tmpDir = await mkdtemp(path.join(os.tmpdir(), "coord-selfheal-"))
    let verifyRes: { readonly ok: boolean; readonly detail: string }
    try {
      await writeFile(path.join(tmpDir, "journal.jsonl"), journalText, "utf8"); await writeFile(path.join(tmpDir, "expect.json"), expectText, "utf8")
      verifyRes = await verifyFn(tmpDir)
    } finally { await rm(tmpDir, { recursive: true, force: true }) }

    if (verifyRes.ok || verifyRes.detail.startsWith("No replay targets found")) {
      if (!opts?.silent) console.log(`[self-heal] dropped scenario ${scenario.id} (${trigger.signature}): ${verifyRes.detail}`)
      droppedGreen.push({ id: scenario.id, signature: trigger.signature, trigger: trigger.kind, detail: verifyRes.detail })
      continue
    }

    const targetDir = path.join(scenariosDir, scenario.id)
    let ticketNumber: number | null = null, ticketUrl: string | null = null
    if (!dryRun) {
      if (!existsSync(targetDir)) await mkdir(targetDir, { recursive: true })
      await writeFile(path.join(targetDir, "journal.jsonl"), journalText, "utf8"); await writeFile(path.join(targetDir, "expect.json"), expectText, "utf8")
      const ticketRes = await openTicketFn({ repo: ticketRepo, title: `[self-heal] ${trigger.kind}: ${trigger.signature}`, body: buildFixTicketBody(scenario, targetDir, verifyRes.detail), labels: ["stage:todo", "type:standard", "priority:2"] })
      ticketUrl = ticketRes.url ?? null; ticketNumber = ticketRes.ticketNumber ?? parseIssueNum(ticketUrl)
    }
    const fixEvent = normRow({
      v: JOURNAL_SCHEMA_VERSION, ts: effNow, event: "fix_ticket_opened", actor: "self_heal", repo: trigger.repo ?? ticketRepo,
      ticket: ticketNumber ?? asPosInt(trigger.ticket) ?? asPosInt(trigger.pr) ?? 1, pr: trigger.pr, head: trigger.head,
      data: { signature: trigger.signature, scenario_id: scenario.id, trigger: trigger.kind, ticket_number: ticketNumber, ...(dryRun ? {} : { scenario_dir: targetDir, red_detail: verifyRes.detail }), ...(ticketUrl ? { ticket_url: ticketUrl } : {}) }
    }, effNow, "self_heal")
    if (!dryRun) emittedEvents.push(fixEvent)
    captured.push({ id: scenario.id, signature: trigger.signature, trigger: trigger.kind, scenarioDir: targetDir, redDetail: verifyRes.detail, ticketNumber, ticketUrl, event: fixEvent })
  }
  return { triggers, captured, droppedGreen, skippedDuplicate, events: emittedEvents }
}
