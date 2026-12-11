import crypto from "node:crypto"
import { existsSync, readFileSync, realpathSync, statSync, writeFileSync } from "node:fs"
import { mkdir, readdir, readFile, rename, stat, unlink, writeFile } from "node:fs/promises"
import path from "node:path"
import { runIsolationProbes } from "./sandbox"
import { DEFAULT_STATE_DIR, errMsg, execCmd, isRecord, SHA_RE, sha256Hex, sOpt, splitLines, type UnknownRecord, vendorOf } from "./state"

export interface BlindGateInput {
  readonly repo: string; readonly ticket: number | null; readonly pr: number | null; readonly head: string
  readonly acceptanceCriteria: string; readonly diff: string; readonly checkCommand: string
  readonly checkExitCode: number; readonly checkOutput: string; readonly uiVisual?: boolean
}

export function boundText(text: string, maxChars: number, mode: "head" | "tail"): string {
  const cap = Math.max(0, maxChars)
  if (text.length <= cap) return text
  const marker = `\n[...truncated ${text.length - cap} chars]\n`
  return mode === "head" ? `${text.slice(0, cap)}${marker}` : `${marker}${text.slice(text.length - cap)}`
}

export function buildBlindGatePrompt(input: BlindGateInput): string {
  const target = input.pr ? `${input.repo}#${input.pr}` : input.ticket ? `${input.repo}#${input.ticket}` : input.repo
  const tags = [`CHECK: PASS|FAIL ${input.head}`, ...(input.uiVisual ? [`UI_VISUAL: PASS|FAIL ${input.head}`] : [])]
  return [
    `Blind review for ${target} at exact head ${input.head}.`,
    "Judge strictly from the quoted acceptance criteria, git diff, and verbatim host check output below. Cite verbatim quotes for every finding.",
    'Grounding rule: every backticked or double-quoted span inside findings[].text is verified verbatim against ## Git Diff and ## Host Check; never abbreviate quotes with "..." or wrap hypothetical commands/identifiers in backticks or quotes. If VERDICT is PASS with no blocking issues, emit "findings":[].',
    "", "## Acceptance Criteria", input.acceptanceCriteria.trim() || "(none provided)",
    "", "## Git Diff", "```diff", boundText(input.diff.trimEnd(), 60_000, "head"), "```",
    "", `## Host Check (${input.checkCommand}, exit ${input.checkExitCode})`, "```text", boundText(input.checkOutput.trimEnd(), 16_000, "tail"), "```",
    "", "## Required Output Format",
    '1. A ```json block: {"verdict":"PASS"|"FAIL","findings":[{"severity":"critical"|"major"|"minor"|null,"path":"...","line":null,"text":"..."}]}',
    `2. Evidence line(s): ${tags.join(", ")}`,
    "3. Final line: VERDICT: PASS or VERDICT: FAIL"
  ].join("\n")
}

const FENCE_RE = /```.*?```/gs, JSON_BLOCK_RE = /```json\s*(\{.*?\})\s*```/gs
const JSON_FENCE_START_RE = /```json\b/i
const EVIDENCE_RE = /^[ \t]*(CHECK|PROVIDES|UI_VISUAL):[ \t]+(PASS|FAIL)\b(?:[ \t]+([0-9a-f]{40})\b)?/gm
const VERDICT_LINE_RE = /^VERDICT:\s*(PASS|FAIL)\b/
type VerdictFinding = UnknownRecord & { severity: string | null; path: string; text: string; quote?: unknown; quotes?: unknown }
type VerdictBlock = UnknownRecord & { verdict: string; findings: Array<VerdictFinding> }

const isValidFinding = (e: unknown): e is VerdictFinding =>
  isRecord(e) && (e.severity === null || typeof e.severity === "string") && typeof e.path === "string" && typeof e.text === "string" &&
  Object.prototype.hasOwnProperty.call(e, "line") && (e.line === null || (typeof e.line === "number" && Number.isInteger(e.line)))

function extractVerdictBlock(reply: string): { block: VerdictBlock | null; hasJsonFence: boolean } {
  const hasJsonFence = JSON_FENCE_START_RE.test(reply)
  const jsonMatches = Array.from(reply.matchAll(JSON_BLOCK_RE), (m) => m[1] ?? "")
  for (let i = jsonMatches.length - 1; i >= 0; i -= 1) {
    try {
      const p: unknown = JSON.parse(jsonMatches[i]!)
      if (isRecord(p) && (p.verdict === "PASS" || p.verdict === "FAIL") && Array.isArray(p.findings)) {
        const findings = p.findings.filter(isValidFinding)
        if (findings.length === p.findings.length) return { block: { ...p, verdict: p.verdict, findings }, hasJsonFence }
      }
    } catch {}
  }
  return { block: null, hasJsonFence }
}

export type GroundedReply = { readonly __brand: "GroundedReply"; readonly reply: string; readonly checkedQuotes: number; readonly groundedQuotes: ReadonlyArray<string> }
export type QuoteGroundingResult =
  | { readonly ok: true; readonly checkedQuotes: number; readonly groundedQuotes: ReadonlyArray<string>; readonly ungroundedQuotes: ReadonlyArray<string>; readonly grounded: GroundedReply }
  | { readonly ok: false; readonly checkedQuotes: number; readonly groundedQuotes: ReadonlyArray<string>; readonly ungroundedQuotes: ReadonlyArray<string>; readonly reason: string }

export function extractEvidenceSections(prompt: string): string {
  const lines = splitLines(prompt)
  if (!lines.some((l) => /^## (?:Git Diff|Host Check)\b/.test(l))) {
    return lines.some((l) => /^## (?:Acceptance Criteria|Required Output Format)\b/.test(l)) ? "" : prompt
  }
  const out: string[] = []
  let keep = false
  for (const l of lines) {
    if (l.startsWith("## ")) { keep = /^## (?:Git Diff|Host Check)\b/.test(l); if (keep) out.push(l) }
    else if (keep) out.push(l)
  }
  return out.join("\n")
}

/** Verify that cited quotes in blind gate findings exist verbatim in the embedded diff/check sections. */
export function verifyGateQuoteGrounding(reply: string, prompt: string): QuoteGroundingResult {
  if (typeof reply !== "string" || !reply.trim()) return { ok: false, checkedQuotes: 0, groundedQuotes: [], ungroundedQuotes: [], reason: "empty_reply" }
  if (typeof prompt !== "string" || !prompt) return { ok: false, checkedQuotes: 0, groundedQuotes: [], ungroundedQuotes: [], reason: "empty_prompt" }
  const { block, hasJsonFence } = extractVerdictBlock(reply)
  if (!block) return { ok: false, checkedQuotes: 0, groundedQuotes: [], ungroundedQuotes: [], reason: hasJsonFence ? "malformed_json" : "malformed_reply" }
  const evidence = extractEvidenceSections(prompt)
  const seen = new Set<string>(), grounded: Array<string> = [], ungrounded: Array<string> = []
  const checkQuote = (raw: unknown) => {
    if (typeof raw !== "string" || !raw.trim()) { ungrounded.push(String(raw ?? "")); return }
    if (seen.has(raw)) return
    seen.add(raw)
    if (evidence.includes(raw)) grounded.push(raw); else ungrounded.push(raw)
  }
  for (const f of block.findings) {
    if (Object.prototype.hasOwnProperty.call(f, "quote") && f.quote !== null && f.quote !== undefined) checkQuote(f.quote)
    if (Array.isArray(f.quotes)) for (const q of f.quotes) checkQuote(q)
    for (const m of f.text.matchAll(/`([^`\n]+)`/g)) { const q = m[1]; if (q && q.trim()) checkQuote(q) }
    for (const m of f.text.matchAll(/"([^"\n]+)"/g)) { const q = m[1]; if (q && q.trim()) checkQuote(q) }
  }
  if (ungrounded.length > 0) return { ok: false, checkedQuotes: grounded.length + ungrounded.length, groundedQuotes: grounded, ungroundedQuotes: ungrounded, reason: "ungrounded_quote" }
  const groundedObj: GroundedReply = { __brand: "GroundedReply", reply, checkedQuotes: grounded.length, groundedQuotes: grounded }
  return { ok: true, checkedQuotes: grounded.length, groundedQuotes: grounded, ungroundedQuotes: ungrounded, grounded: groundedObj }
}

export function parseGateReply(reply: string, head: string, opts?: { provides?: boolean; uiVisual?: boolean }): "PASS" | "FAIL" | "CONFLICT" | null {
  if (typeof reply !== "string" || !reply.trim() || !head) return null
  const provides = opts?.provides ?? false, uiVisual = opts?.uiVisual ?? false
  const nonempty = splitLines(reply).filter((l) => l.trim().length > 0), lastLine = nonempty[nonempty.length - 1]
  const terminal = (lastLine ? VERDICT_LINE_RE.exec(lastLine.replace(/[*`_]/g, ""))?.[1] : undefined) ?? null
  const { block, hasJsonFence } = extractVerdictBlock(reply)
  if (hasJsonFence && block === null) return null
  const lines = splitLines(reply.replace(FENCE_RE, "\n")).map((l) => l.trimEnd()), plain = lines.map((l) => l.replace(/[*`]|(?<!\w)_|_(?!\w)/g, ""))
  const statuses: Array<readonly [string, string]> = [], statusKeys = new Set<string>()
  for (const m of plain.join("\n").matchAll(EVIDENCE_RE)) {
    const [, tag, status, sha] = m
    if (tag && status && (!sha || sha === head)) { const k = `${tag}:${status}`; if (!statusKeys.has(k)) { statusKeys.add(k); statuses.push([tag, status]) } }
  }
  const outcome = block !== null ? (terminal === null || terminal === String(block.verdict) ? String(block.verdict) : "CONFLICT") : terminal
  if (outcome === "CONFLICT" || ((outcome === "PASS" || outcome === "FAIL") && statuses.some(([t, s]) => s === "FAIL" && (outcome === "PASS" || statusKeys.has(`${t}:PASS`))))) return "CONFLICT"
  const chk = `CHECK: PASS ${head}`, prv = `PROVIDES: PASS ${head}`, uiv = `UI_VISUAL: PASS ${head}`
  const hasTags = (arr: ReadonlyArray<string>) => arr.includes(chk) && (!provides || arr.includes(prv)) && (!uiVisual || arr.includes(uiv))
  const onlyMinor = terminal === "FAIL" && block !== null && block.findings.length > 0 && block.findings.every((f) => f.severity === "minor") && hasTags(plain) && !statuses.some(([, s]) => s === "FAIL")
  if (onlyMinor || (terminal === "PASS" && hasTags(lines))) return "PASS"
  return terminal === "FAIL" ? "FAIL" : null
}

const KNOWN_VENDORS = new Set(["anthropic", "openai", "google", "xai", "moonshot", "deepseek", "zai", "qwen", "minimax", "cursor"])
const normVendor = (v: string | null | undefined): string | null => { const s = sOpt(v); return !s ? null : vendorOf(s) ?? (KNOWN_VENDORS.has(s.toLowerCase()) ? s.toLowerCase() : null) }

export type GateVerdictInput =
  | { readonly grounded: GroundedReply; readonly reply?: never; readonly verdict?: string; readonly reviewerModel?: string | null; readonly thread?: string | null }
  | { readonly grounded?: undefined; readonly reply?: never; readonly verdict: "PASS" | "FAIL" | "SPLIT"; readonly reviewerModel?: string | null; readonly thread?: string | null }

export function decideGate(
  verdicts: ReadonlyArray<GateVerdictInput>,
  opts: { head: string; builderVendor?: string | null; builderThread?: string | null; uiVisual?: boolean; prompt?: string }
): { verdict: "PASS" | "FAIL" | "SPLIT" | "none"; rejected: string[] } {
  const rejected: string[] = [], outs: string[] = [], bVendor = normVendor(opts.builderVendor)
  for (const v of verdicts) {
    if (opts.builderThread && v.thread && v.thread === opts.builderThread) { rejected.push("same_thread"); continue }
    const rVendor = normVendor(v.reviewerModel)
    if (bVendor && rVendor && bVendor === rVendor) { rejected.push("same_vendor"); continue }
    let out: string | null = null
    if (v.grounded !== undefined) {
      if (v.grounded.__brand !== "GroundedReply" || typeof v.grounded.reply !== "string") { rejected.push("ungrounded_quote"); continue }
      const parsed = parseGateReply(v.grounded.reply, opts.head, { uiVisual: opts.uiVisual }); if (parsed === null) continue
      if (opts.prompt !== undefined) {
        const grounding = verifyGateQuoteGrounding(v.grounded.reply, opts.prompt)
        if (!grounding.ok) { rejected.push(grounding.reason ?? "ungrounded_quote"); continue }
      }
      out = parsed === "CONFLICT" ? "SPLIT" : parsed; if (v.verdict && v.verdict !== out) out = "SPLIT"
    } else if (v.verdict === "PASS" || v.verdict === "FAIL" || v.verdict === "SPLIT") out = v.verdict
    if (!out) continue
    if (out === "PASS" && bVendor && !rVendor) { rejected.push("unknown_reviewer_vendor"); continue }
    outs.push(out)
  }
  const hasP = outs.includes("PASS"), hasF = outs.includes("FAIL"), hasS = outs.includes("SPLIT")
  return { verdict: hasS || (hasP && hasF) ? "SPLIT" : hasF ? "FAIL" : hasP ? "PASS" : "none", rejected }
}

export async function checkAgentRulesCap(repoRoot: string, nowDate?: string): Promise<{
  ok: boolean; wordCount: number; ruleCount: number; expired: string[]; missingRefs: string[]; detail: string
}> {
  const root = path.resolve(repoRoot), rulesFile = path.join(root, "coordinator", "config", "AGENT-RULES.md")
  if (!existsSync(rulesFile)) return { ok: false, wordCount: 0, ruleCount: 0, expired: [], missingRefs: ["coordinator/config/AGENT-RULES.md"], detail: "Missing coordinator/config/AGENT-RULES.md" }
  const text = await readFile(rulesFile, "utf8"), today = nowDate ?? new Date().toISOString().slice(0, 10)
  const zwWords = text.replace(/[\u200B-\u200D\uFEFF\u2060]/g, " ").trim()
  const wordCount = zwWords ? zwWords.split(/\s+/).length : 0
  const rules = splitLines(text.replace(/[\u200B-\u200D\uFEFF\u2060]/g, "")).filter((l) => /^\s*\d+\.\s+/.test(l))
  const expired: string[] = [], missingRefs: string[] = [], seen = new Set<string>()
  rules.forEach((line, i) => {
    const m = /\[expires:\s*(\d{4}-\d{2}-\d{2})\]\s*$/.exec(line)
    if (!m?.[1]) expired.push(`rule#${i + 1}:missing-expiry`); else if (m[1] < today) expired.push(m[1])
  })
  for (const m of text.matchAll(/`([^`\n]+)`/g)) {
    const ref = m[1]?.trim() ?? ""
    if (!ref || ref.includes(" ") || ref.includes("://") || ref.startsWith("/") || ref.startsWith("~") || ref.includes("*")) continue
    if (!(ref.includes("/") || /\.(?:md|ts|py|json|sh)$/.test(ref)) || seen.has(ref)) continue
    seen.add(ref); if (!existsSync(path.join(root, ref))) missingRefs.push(ref)
  }
  const ok = rules.length <= 8 && wordCount <= 250 && expired.length === 0 && missingRefs.length === 0
  return { ok, wordCount, ruleCount: rules.length, expired, missingRefs, detail: ok ? `${rules.length}/8 rules, ${wordCount}/250 words, 0 expired, 0 missing refs` : `rules=${rules.length}/8 words=${wordCount}/250 expired=${expired.length} missingRefs=${missingRefs.length}` }
}

const walkFiles = async (dir: string, root: string, out: string[]) => {
  for (const e of await readdir(dir, { withFileTypes: true }).catch(() => [])) {
    const f = path.join(dir, e.name); if (e.isDirectory()) await walkFiles(f, root, out); else out.push(path.relative(root, f).split(path.sep).join("/"))
  }
}

export async function checkNoCiWorkflows(repoRoot: string): Promise<{ ok: boolean; files: string[]; detail: string }> {
  const root = path.resolve(repoRoot), found: string[] = [], gh = path.join(root, ".github", "workflows")
  const ghSt = existsSync(gh) ? await stat(gh).catch(() => null) : null
  if (ghSt?.isDirectory()) await walkFiles(gh, root, found); else if (ghSt) found.push(".github/workflows")
  for (const name of await readdir(root).catch(() => [] as string[])) {
    if (!name.startsWith(".woodpecker")) continue
    const full = path.join(root, name), wst = await stat(full).catch(() => null)
    if (wst?.isDirectory()) await walkFiles(full, root, found); else if (wst) found.push(name)
  }
  found.sort()
  return { ok: found.length === 0, files: found, detail: found.length === 0 ? "0 forbidden workflow files" : `Forbidden workflow files: ${found.join(", ")}` }
}

export async function checkRuntimeCodeCap(
  repoRoot: string, opts?: { maxFiles?: number; maxLoc?: number }
): Promise<{ ok: boolean; fileCount: number; totalLines: number; detail: string }> {
  const maxFiles = opts?.maxFiles ?? 6, maxLoc = opts?.maxLoc ?? 2500
  const srcDir = path.join(path.resolve(repoRoot), "coordinator", "core-ts", "src")
  if (!(existsSync(srcDir) && (await stat(srcDir).catch(() => null))?.isDirectory())) {
    return { ok: true, fileCount: 0, totalLines: 0, detail: "not applicable (no coordinator/core-ts/src)" }
  }
  const rels: string[] = []; await walkFiles(srcDir, srcDir, rels)
  const tsFiles = rels.filter((f) => f.endsWith(".ts")).sort(); let totalLines = 0
  for (const rel of tsFiles) totalLines += splitLines(await readFile(path.join(srcDir, rel), "utf8")).length
  const ok = tsFiles.length <= maxFiles && totalLines <= maxLoc
  return { ok, fileCount: tsFiles.length, totalLines, detail: ok ? `${tsFiles.length}/${maxFiles} files, ${totalLines}/${maxLoc} LOC` : `cap exceeded: ${tsFiles.length}/${maxFiles} files, ${totalLines}/${maxLoc} LOC` }
}

const globToRe = (pat: string): RegExp => new RegExp(`^${[...pat].map((c) => (c === "*" ? ".*" : c === "?" ? "." : "\\^$.|+()[]{}".includes(c) ? `\\${c}` : c)).join("")}$`)

export async function checkFindingRules(
  repoRoot: string, rulesPath?: string, files?: ReadonlyArray<string | { path: string; content?: string }> | Readonly<Record<string, string>>
): Promise<{ ok: boolean; checkedFiles: number; violations: Array<{ ruleId: string; path: string; message: string }> }> {
  const root = path.resolve(repoRoot), rPath = path.resolve(rulesPath ?? path.join(root, "scripts", "finding_rules.json"))
  const raw: unknown = JSON.parse(await readFile(rPath, "utf8"))
  if (!Array.isArray(raw)) throw new Error(`Finding rules file ${rPath} must be an array`)
  const rules = raw.map((r) => {
    if (!isRecord(r) || typeof r.id !== "string" || r.check !== "grep" || typeof r.paths !== "string" || typeof r.pattern !== "string" || typeof r.message !== "string") throw new Error("Invalid finding rule")
    return { id: r.id, paths: r.paths, pattern: r.pattern, scope: r.scope === "file" ? "file" as const : "added" as const, message: r.message }
  })
  const git = (args: ReadonlyArray<string>) => execCmd(["git", "-C", root, ...args]).catch(() => ({ code: 1, stdout: "", stderr: "" }))
  const normRel = (p: string) => (path.isAbsolute(p) ? path.relative(root, p) : p).split(path.sep).join("/")
  const entries: Array<{ relPath: string; content?: string }> = [], untracked = new Set<string>(); let mergeBase: string | null = null
  if (files === undefined) {
    const [mb, hr, ls] = await Promise.all([git(["merge-base", "origin/main", "HEAD"]), git(["rev-parse", "--verify", "HEAD"]), git(["ls-files", "--others", "--exclude-standard"])])
    mergeBase = mb.code === 0 && mb.stdout.trim() ? mb.stdout.trim() : hr.code === 0 && hr.stdout.trim() ? "HEAD" : null
    const seen = new Set<string>()
    for (const r of await Promise.all((mergeBase ? [["diff", "--name-only", mergeBase]] : [["diff", "--name-only"], ["diff", "--cached", "--name-only"]]).map(git))) if (r.code === 0) for (const l of splitLines(r.stdout)) if (l.trim()) seen.add(l.trim().split(path.sep).join("/"))
    if (ls.code === 0) for (const l of splitLines(ls.stdout)) if (l.trim()) { const n = l.trim().split(path.sep).join("/"); seen.add(n); untracked.add(n) }
    for (const rel of [...seen].sort()) entries.push({ relPath: rel })
  } else if (Array.isArray(files)) for (const f of files) entries.push(typeof f === "string" ? { relPath: normRel(f) } : { relPath: normRel(f.path), content: f.content })
  else if (isRecord(files)) for (const [k, c] of Object.entries(files)) if (typeof c === "string") entries.push({ relPath: normRel(k), content: c })

  let addedMap: Map<string, string> | null = null; const fileCache = new Map<string, string | null>()
  const readTarget = async (e: { relPath: string; content?: string }, scope: "added" | "file"): Promise<string | null> => {
    if (e.content !== undefined) return e.content
    if (scope === "added" && files === undefined && !untracked.has(e.relPath)) {
      if (!addedMap) {
        const d = await git(mergeBase ? ["diff", "-U0", mergeBase] : ["diff", "-U0", "--cached"]), acc = new Map<string, string[]>(); let cur: string | null = null
        for (const l of splitLines(d.stdout)) {
          if (l.startsWith("diff --git ")) cur = null
          else if (l.startsWith("+++ ")) { const t = l.slice(4).trim(); cur = t === "/dev/null" ? null : (t.startsWith("b/") ? t.slice(2) : t); if (cur && !acc.has(cur)) acc.set(cur, []) }
          else if (cur && l.startsWith("+")) acc.get(cur)!.push(l.slice(1))
        }
        addedMap = new Map(Array.from(acc, ([k, v]) => [k, v.join("\n")]))
      }
      return addedMap.get(e.relPath) ?? null
    }
    if (!fileCache.has(e.relPath)) { const full = path.join(root, e.relPath); fileCache.set(e.relPath, existsSync(full) && (await stat(full).catch(() => null))?.isFile() ? await readFile(full, "utf8") : null) }
    return fileCache.get(e.relPath) ?? null
  }
  const violations: Array<{ ruleId: string; path: string; message: string }> = []
  for (const r of rules) { const pRe = globToRe(r.paths), patRe = new RegExp(r.pattern); for (const e of entries) if (pRe.test(e.relPath)) { const txt = await readTarget(e, r.scope); if (txt !== null && patRe.test(txt)) violations.push({ ruleId: r.id, path: e.relPath, message: r.message }) } }
  return { ok: violations.length === 0, checkedFiles: entries.length, violations }
}

const HEX64_RE = /^[0-9a-f]{64}$/
const isValidImg = (b: Uint8Array): boolean =>
  b.byteLength >= 12 && (
    (b.byteLength >= 33 && b[0] === 0x89 && b[1] === 0x50 && b[2] === 0x4e && b[3] === 0x47 && String.fromCharCode(b[12]!, b[13]!, b[14]!, b[15]!) === "IHDR") ||
    (b[0] === 0xff && b[1] === 0xd8 && b[b.byteLength - 2] === 0xff && b[b.byteLength - 1] === 0xd9) ||
    (String.fromCharCode(b[0]!, b[1]!, b[2]!, b[3]!) === "RIFF" && String.fromCharCode(b[8]!, b[9]!, b[10]!, b[11]!) === "WEBP")
  )
const safeRel = (rel: unknown): rel is string => typeof rel === "string" && Boolean(rel) && !rel.includes("\0") && !path.isAbsolute(rel) && !rel.startsWith("\\") && !rel.split(/[\\/]+/).includes("..")

export function recordUiManifest(uiDir: string, opts: { readonly repo: string; readonly head: string; readonly entries: Iterable<{ readonly path: string; readonly viewport: string; readonly route: string } | readonly [string, string, string]> }) {
  if (!opts.repo.trim() || !SHA_RE.test(opts.head)) throw new Error("invalid repo or head sha")
  const rootReal = realpathSync(uiDir), screenshots: Array<{ path: string; route: string; viewport: string; sha256: string; bytes: number }> = []
  for (const entry of opts.entries) {
    const [rel, viewport, route] = "path" in entry ? [entry.path, entry.viewport, entry.route] : entry
    if (!safeRel(rel) || !viewport || !route) throw new Error(`invalid manifest entry: ${String(rel)}`)
    const target = realpathSync(path.resolve(rootReal, rel)); if (!target.startsWith(`${rootReal}${path.sep}`)) throw new Error(`path escapes ui_dir: ${rel}`)
    const raw = readFileSync(target); if (!isValidImg(raw)) throw new Error(`invalid image header: ${rel}`)
    screenshots.push({ path: rel.split(path.sep).join("/").replace(/^\.\//, ""), route, viewport, sha256: sha256Hex(raw), bytes: raw.byteLength })
  }
  if (screenshots.length === 0) throw new Error("at least one screenshot is required")
  const manifest = { schema_version: 1 as const, repo: opts.repo, head: opts.head, captured_at: new Date().toISOString().replace(/\.\d{3}Z$/, "Z"), screenshots }
  writeFileSync(path.join(rootReal, "manifest.json"), `${JSON.stringify(manifest, null, 2)}\n`, "utf8")
  return manifest
}

function validateManifestCore(data: unknown, opts: { expectedHead: string; expectedRepo?: string | null; minScreenshots?: number }, getBytes: (rel: string) => Uint8Array | string) {
  if (!SHA_RE.test(opts.expectedHead)) return { ok: false, errors: ["invalid expected_head"] }
  if (!isRecord(data) || data.schema_version !== 1 || !Array.isArray(data.screenshots)) return { ok: false, errors: ["malformed manifest schema"] }
  const errors: string[] = [], min = opts.minScreenshots ?? 1
  if (data.head !== opts.expectedHead) errors.push(`head mismatch: expected ${opts.expectedHead}`)
  if (opts.expectedRepo != null && data.repo !== opts.expectedRepo) errors.push("repo mismatch")
  if (data.screenshots.length < min) errors.push(`too few screenshots: ${data.screenshots.length} < ${min}`)
  data.screenshots.forEach((item, idx) => {
    if (!isRecord(item) || !safeRel(item.path) || typeof item.route !== "string" || typeof item.viewport !== "string" || typeof item.sha256 !== "string" || !HEX64_RE.test(item.sha256) || typeof item.bytes !== "number" || item.bytes < 1) { errors.push(`screenshot[${idx}] malformed`); return }
    const got = getBytes(item.path); if (typeof got === "string") { errors.push(got); return }
    if (!isValidImg(got)) { errors.push(`invalid image header: ${item.path}`); return }
    if (got.byteLength !== item.bytes) errors.push(`byte size mismatch: ${item.path}`)
    if (sha256Hex(got) !== item.sha256) errors.push(`sha256 mismatch: ${item.path}`)
  })
  return { ok: errors.length === 0, errors, ...(errors.length === 0 ? { manifest: data } : {}) }
}

export const verifyManifestObject = (manifest: unknown, files: Readonly<Record<string, string | Uint8Array>>, opts: { expectedHead: string; expectedRepo?: string | null; minScreenshots?: number }) =>
  validateManifestCore(manifest, opts, (rel) => Object.hasOwn(files, rel) ? (typeof files[rel] === "string" ? Buffer.from(files[rel], "base64") : files[rel]!) : `missing screenshot: ${rel}`)

export function verifyUiManifest(uiDir: string, opts: { expectedHead: string; expectedRepo?: string | null; minScreenshots?: number }) {
  if (!existsSync(uiDir)) return { ok: false, errors: ["missing manifest.json"] }
  let rootReal: string; try { rootReal = realpathSync(uiDir); if (!statSync(rootReal).isDirectory()) return { ok: false, errors: ["missing manifest.json"] } } catch { return { ok: false, errors: ["missing manifest.json"] } }
  const mPath = path.join(rootReal, "manifest.json"); if (!existsSync(mPath)) return { ok: false, errors: ["missing manifest.json"] }
  let data: unknown; try { data = JSON.parse(readFileSync(mPath, "utf8")) } catch { return { ok: false, errors: ["malformed manifest.json"] } }
  return validateManifestCore(data, opts, (rel) => { const t = path.resolve(rootReal, rel); if (!t.startsWith(`${rootReal}${path.sep}`) || !existsSync(t)) return `missing screenshot: ${rel}`; try { return readFileSync(t) } catch { return `unreadable screenshot: ${rel}` } })
}

export const BASE_CHECK_MANIFEST = ["no_ci_workflows", "finding_rules", "agent_rules_cap", "runtime_loc_cap", "typecheck", "tests"] as const
export const FULL_CHECK_MANIFEST = [...BASE_CHECK_MANIFEST, "isolation_probes"] as const
export const DEFAULT_CHECK_BUDGET_MS = 15_000
export const DEFAULT_CHECK_RECEIPTS_DIR = path.join(DEFAULT_STATE_DIR, "check-receipts")

const LOCKFILE_CANDIDATES = ["package-lock.json", "bot1/package-lock.json", "bun.lock", "bun.lockb", "coordinator/core-ts/bun.lock", "coordinator/core-ts/bun.lockb", "coordinator/core-ts/package-lock.json", "pnpm-lock.yaml", "yarn.lock"] as const

export interface CheckCacheKeyOptions {
  readonly treeSha?: string; readonly nodeVersion?: string; readonly bunVersion?: string
  readonly arch?: string; readonly extraLockfiles?: ReadonlyArray<string>; readonly coordBinarySha?: string | null
}

/** Deterministic check cache key hashing tree, lockfiles, runtime versions, arch, check.sh, finding_rules.json, manifest, and coord binary. */
export async function computeCheckCacheKey(worktree: string, repoRoot?: string, opts?: CheckCacheKeyOptions): Promise<string | null> {
  const wt = path.resolve(worktree), rr = repoRoot ? path.resolve(repoRoot) : null
  let treeSha = sOpt(opts?.treeSha)
  if (!treeSha) {
    const tr = await execCmd(["git", "-C", wt, "rev-parse", "--verify", "HEAD^{tree}"]).catch(() => ({ code: 1, stdout: "", stderr: "" }))
    const sha = tr.code === 0 ? tr.stdout.trim() : ""
    if (!SHA_RE.test(sha)) return null
    treeSha = sha
  }
  const lockCandidates = Array.from(new Set([...LOCKFILE_CANDIDATES, ...(opts?.extraLockfiles ?? [])])).sort()
  const lockfiles: Record<string, string> = {}
  for (const rel of lockCandidates) { const raw = await readFile(path.join(wt, rel)).catch(() => null); if (raw) lockfiles[rel] = sha256Hex(raw) }
  const checkShRaw = await readFile(path.join(wt, "scripts", "check.sh")).catch(() => null)
  const checkShSha = checkShRaw ? sha256Hex(checkShRaw) : null
  if (!checkShRaw && rr && rr !== wt) {
    for (const rel of ["coordinator/core-ts/bun.lock", "coordinator/core-ts/bun.lockb", "coordinator/core-ts/package-lock.json"]) {
      if (Object.hasOwn(lockfiles, rel)) continue
      const raw = await readFile(path.join(rr, rel)).catch(() => null); if (raw) lockfiles[`repoRoot:${rel}`] = sha256Hex(raw)
    }
  }
  const findingRulesRaw = !checkShRaw
    ? ((await readFile(path.join(wt, "scripts", "finding_rules.json")).catch(() => null))
      ?? (rr && rr !== wt ? await readFile(path.join(rr, "scripts", "finding_rules.json")).catch(() => null) : null))
    : null
  const findingRulesSha = findingRulesRaw ? sha256Hex(findingRulesRaw) : null
  const manifestHash = sha256Hex(JSON.stringify(BASE_CHECK_MANIFEST))
  let coordBinarySha = sOpt(opts?.coordBinarySha)
  if (!coordBinarySha && process.execPath && !/^bun(?:\.exe)?$/i.test(path.basename(process.execPath))) {
    const binRaw = await readFile(process.execPath).catch(() => null); if (binRaw) coordBinarySha = sha256Hex(binRaw)
  }
  const nodeVersion = opts?.nodeVersion ?? process.versions.node ?? ""
  const bunVersion = opts?.bunVersion ?? (process.versions as Record<string, string | undefined>).bun ?? ""
  const arch = opts?.arch ?? process.arch
  return sha256Hex(JSON.stringify({ v: 1, treeSha, lockfiles, nodeVersion, bunVersion, arch, checkShSha, findingRulesSha, manifestHash, coordBinarySha }))
}

export interface CheckReceipt {
  readonly v: 1; readonly key: string; readonly command: string; readonly exitCode: number
  readonly output: string; readonly elapsedMs: number; readonly recordedAt: number
}

export function resolveCheckReceiptsDir(receiptsDir?: string): string {
  return path.resolve(receiptsDir ?? sOpt(process.env.COORD_CHECK_RECEIPTS_DIR) ?? DEFAULT_CHECK_RECEIPTS_DIR)
}

export async function readCheckReceipt(key: string, receiptsDir?: string): Promise<CheckReceipt | null> {
  if (!HEX64_RE.test(key)) return null
  const raw = await readFile(path.join(resolveCheckReceiptsDir(receiptsDir), `${key}.json`), "utf8").catch(() => null)
  if (!raw) return null
  try {
    const p: unknown = JSON.parse(raw)
    if (!isRecord(p) || p.v !== 1 || p.key !== key || typeof p.command !== "string" || typeof p.exitCode !== "number" || !Number.isInteger(p.exitCode) || typeof p.output !== "string") return null
    return { v: 1, key, command: p.command, exitCode: p.exitCode, output: p.output, elapsedMs: typeof p.elapsedMs === "number" && Number.isFinite(p.elapsedMs) ? p.elapsedMs : 0, recordedAt: typeof p.recordedAt === "number" && Number.isFinite(p.recordedAt) ? p.recordedAt : 0 }
  } catch { return null }
}

export async function writeCheckReceipt(receipt: CheckReceipt, receiptsDir?: string): Promise<string | null> {
  if (!HEX64_RE.test(receipt.key)) return null
  const dir = resolveCheckReceiptsDir(receiptsDir), target = path.join(dir, `${receipt.key}.json`)
  const tmp = path.join(dir, `.receipt-${receipt.key.slice(0, 12)}-${crypto.randomUUID().slice(0, 8)}.tmp`)
  await mkdir(dir, { recursive: true })
  try { await writeFile(tmp, `${JSON.stringify(receipt, null, 2)}\n`, "utf8"); await rename(tmp, target); return target }
  catch (err) { await unlink(tmp).catch(() => undefined); throw err }
}

export interface CheckItemResult { readonly name: string; readonly ok: boolean; readonly status: "PASS" | "FAIL" | "SKIP"; readonly detail: string; readonly elapsed_ms: number }

export function verifyCheckManifest(checks: ReadonlyArray<{ readonly name: string; readonly status: string }>, expectedManifest: ReadonlyArray<string>): { readonly ok: boolean; readonly missing: Array<string>; readonly detail: string } {
  const ran = new Set(checks.filter((c) => c.status !== "SKIP").map((c) => c.name))
  const missing = expectedManifest.filter((step) => !ran.has(step))
  return { ok: missing.length === 0, missing, detail: missing.length === 0 ? `${expectedManifest.length}/${expectedManifest.length} manifest steps ran` : `missing manifest step(s): ${missing.join(", ")}` }
}

export interface RunCheckSuiteOptions {
  readonly repoRoot: string; readonly coreTsDir?: string; readonly full?: boolean; readonly dryRun?: boolean; readonly proofPath?: string
  readonly budgetMs?: number; readonly enforceBudget?: boolean; readonly expectedManifest?: ReadonlyArray<string>
  readonly checkOverrides?: Readonly<Record<string, () => Promise<{ ok: boolean; status?: "PASS" | "FAIL" | "SKIP"; detail: string }>>>
}

export async function runCheckSuite(opts: RunCheckSuiteOptions): Promise<{
  ok: boolean; elapsed_ms: number; checks: Array<CheckItemResult>; budget_ms?: number; missing_checks?: ReadonlyArray<string>
}> {
  const t0 = performance.now(), repoRoot = path.resolve(opts.repoRoot), coreTsDir = path.resolve(opts.coreTsDir ?? path.join(repoRoot, "coordinator", "core-ts"))
  const enforceBudget = Boolean(opts.enforceBudget), budgetMs = opts.budgetMs ?? DEFAULT_CHECK_BUDGET_MS
  const runOne = async (name: string, fn: () => Promise<{ ok: boolean; status?: "PASS" | "FAIL" | "SKIP"; detail: string }>): Promise<CheckItemResult> => {
    const ct0 = performance.now(), runner = opts.checkOverrides?.[name] ?? fn
    try { const r = await runner(); return { name, ok: r.ok, status: r.status ?? (r.ok ? "PASS" as const : "FAIL" as const), detail: r.detail, elapsed_ms: Math.round(performance.now() - ct0) } }
    catch (err) { return { name, ok: false, status: "FAIL" as const, detail: errMsg(err), elapsed_ms: Math.round(performance.now() - ct0) } }
  }
  const failDetail = (r: { code: number; stdout: string; stderr: string }) => { const c = [r.stdout.trim(), r.stderr.trim()].filter(Boolean).join("\n"); return c ? boundText(c, 4000, "tail") : `exit ${r.code}` }
  const timeoutOpt = enforceBudget ? { timeoutMs: Math.max(1, budgetMs) } : {}
  const tasks: Array<Promise<CheckItemResult>> = [
    runOne("no_ci_workflows", () => checkNoCiWorkflows(repoRoot)),
    runOne("finding_rules", async () => { const r = await checkFindingRules(repoRoot); return { ok: r.ok, detail: r.ok ? `${r.checkedFiles} file(s) clean` : r.violations.map((v) => `${v.ruleId}: ${v.path}`).join("; ") } }),
    runOne("agent_rules_cap", () => checkAgentRulesCap(repoRoot)),
    runOne("runtime_loc_cap", () => checkRuntimeCodeCap(repoRoot)),
    runOne("typecheck", async () => { const r = await execCmd(["bun", "run", "tsc", "--noEmit"], { cwd: coreTsDir, ...timeoutOpt }); return { ok: r.code === 0, detail: r.code === 0 ? "tsc --noEmit passed" : failDetail(r) } }),
    runOne("tests", async () => { const r = await execCmd(["bun", "test"], { cwd: coreTsDir, ...timeoutOpt }); return { ok: r.code === 0, detail: r.code === 0 ? splitLines(r.stdout)[0] ?? "bun test passed" : failDetail(r) } })
  ]
  if (opts.full) tasks.push(runOne("isolation_probes", async () => { const r = await runIsolationProbes(); return { ok: r.status === "PASS" && r.vacuous === 0, status: r.status, detail: `status=${r.status} vacuous=${r.vacuous}` } }))
  const checks = await Promise.all(tasks), expectedManifest = opts.expectedManifest ?? (opts.full ? FULL_CHECK_MANIFEST : BASE_CHECK_MANIFEST)
  const manifest = verifyCheckManifest(checks, expectedManifest)
  if (!manifest.ok) checks.push({ name: "manifest_ratchet", ok: false, status: "FAIL", detail: manifest.detail, elapsed_ms: 0 })
  const elapsed_ms = Math.round(performance.now() - t0)
  if (enforceBudget && elapsed_ms > budgetMs) checks.push({ name: "budget_exceeded", ok: false, status: "FAIL", detail: `elapsed ${elapsed_ms}ms exceeded budget ${budgetMs}ms`, elapsed_ms })
  const ok = checks.every((c) => c.ok)
  if (opts.proofPath && !opts.dryRun) {
    const resolved = path.resolve(opts.proofPath); await mkdir(path.dirname(resolved), { recursive: true })
    await writeFile(resolved, [`# Coordinator Check Receipt`, `- Overall: **${ok ? "PASS" : "FAIL"}**`, `- Elapsed: ${elapsed_ms}ms`, "", ...checks.map((c) => `- ${c.name}: **${c.status}** (${c.elapsed_ms}ms, ${c.detail})`)].join("\n") + "\n", "utf8")
  }
  return { ok, elapsed_ms, checks, ...(enforceBudget ? { budget_ms: budgetMs } : {}), ...(manifest.missing.length > 0 ? { missing_checks: manifest.missing } : {}) }
}
