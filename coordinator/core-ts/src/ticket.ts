import { readFile } from "node:fs/promises"
import os from "node:os"
import path from "node:path"
import { DEFAULT_TEMPLATE, extractScope, templateStatus } from "./start"
import { errMsg, execCmd, isRecord, partition1, REPO_RE, resolveRepoRoot, splitLines, type UnknownRecord } from "./util"

export { DEFAULT_TEMPLATE }
export type GhFn = (args: ReadonlyArray<string>) => Promise<readonly [number, string]>
export interface TicketsLimits { readonly maxCodeFiles: number; readonly maxCodeLines: number }
export interface TicketsConfig { readonly repos?: Readonly<Record<string, unknown>>; readonly labels?: Readonly<Record<string, ReadonlyArray<string>>>; readonly template: ReadonlyArray<string>; readonly openOnlySections?: ReadonlyArray<string>; readonly limits: TicketsLimits }
export interface TicketValidationResult { readonly ok: boolean; readonly missingSections: ReadonlyArray<string>; readonly emptySections: ReadonlyArray<string>; readonly codeFiles: ReadonlyArray<string>; readonly codeLines: number | null; readonly maxCodeFiles: number; readonly maxCodeLines: number; readonly errors: ReadonlyArray<string> }
export interface TicketSummary { readonly number: number; readonly title: string; readonly state: string; readonly labels: ReadonlyArray<string>; readonly url: string | null; readonly updatedAt: string | null; readonly stage: string | null; readonly priority: string | null; readonly type: string | null }
export interface TicketCliResult { readonly code: number; readonly stdout?: string; readonly stderr?: string }
export interface TicketRunOptions { readonly ghFn?: GhFn; readonly configPath?: string; readonly cwd?: string }
export class TicketError extends Error { readonly code: number; constructor(message: string, code = 1) { super(message); this.name = "TicketError"; this.code = code } }

const DEFAULT_LIMITS: TicketsLimits = { maxCodeFiles: 3, maxCodeLines: 150 }
export const defaultGhFn: GhFn = async (args) => {
  const r = await execCmd(["gh", ...args])
  return [r.code, r.code === 0 ? r.stdout : (r.stderr.trim() || r.stdout.trim())] as const
}

const parsePositiveInt = (raw: string, label: string): number => {
  if (!/^[1-9][0-9]*$/.test(raw.trim())) throw new TicketError(`invalid ${label} ${JSON.stringify(raw)}, expected positive integer`)
  return Number.parseInt(raw.trim(), 10)
}
const validateRepo = (repo: string): string => { const t = repo.trim(); if (!REPO_RE.test(t)) throw new TicketError(`invalid --repo ${JSON.stringify(repo)}, expected owner/repo`); return t }
const parseLabels = (raw: ReadonlyArray<string>): Array<string> => {
  const out: Array<string> = []
  for (const e of raw) for (const part of e.split(",")) { const t = part.trim(); if (t && !out.includes(t)) out.push(t) }
  return out
}

const parseTicketsConfigObject = (parsed: unknown, source: string): TicketsConfig => {
  if (!isRecord(parsed)) throw new TicketError(`invalid tickets config ${source}: expected JSON object`)
  if (!Array.isArray(parsed.template) || parsed.template.length === 0 || !parsed.template.every((s) => typeof s === "string" && s.trim().length > 0)) throw new TicketError(`invalid tickets config ${source}: template must be a non-empty array of strings`)
  const rl = isRecord(parsed.limits) ? parsed.limits : {}
  const maxCodeFiles = typeof rl.maxCodeFiles === "number" && Number.isInteger(rl.maxCodeFiles) && rl.maxCodeFiles > 0 ? rl.maxCodeFiles : DEFAULT_LIMITS.maxCodeFiles
  const maxCodeLines = typeof rl.maxCodeLines === "number" && Number.isInteger(rl.maxCodeLines) && rl.maxCodeLines > 0 ? rl.maxCodeLines : DEFAULT_LIMITS.maxCodeLines
  return {
    repos: isRecord(parsed.repos) ? parsed.repos : undefined, labels: isRecord(parsed.labels) ? (parsed.labels as Readonly<Record<string, ReadonlyArray<string>>>) : undefined,
    template: parsed.template, openOnlySections: Array.isArray(parsed.openOnlySections) ? parsed.openOnlySections.filter((s): s is string => typeof s === "string") : undefined,
    limits: { maxCodeFiles, maxCodeLines }
  }
}

export async function loadTicketsConfig(configPath?: string, cwd?: string): Promise<TicketsConfig> {
  const baseCwd = cwd ?? process.cwd()
  if (configPath !== undefined) {
    const resolved = path.resolve(baseCwd, configPath)
    let raw: string; try { raw = await readFile(resolved, "utf8") } catch (err) { throw new TicketError(`cannot read config ${resolved}: ${errMsg(err)}`) }
    let parsed: unknown; try { parsed = JSON.parse(raw) } catch (err) { throw new TicketError(`invalid JSON in config ${resolved}: ${errMsg(err)}`) }
    return parseTicketsConfigObject(parsed, resolved)
  }
  const candidates = [process.env.COORDQ_TICKETS_CONFIG, path.resolve(baseCwd, "coordinator", "config", "tickets.json"), path.join(resolveRepoRoot(), "coordinator", "config", "tickets.json"), path.join(os.homedir(), ".coordinator", "tickets.json")].filter((c): c is string => Boolean(c))
  for (const cand of candidates) {
    try { return parseTicketsConfigObject(JSON.parse(await readFile(cand, "utf8")), cand) }
    catch (err) { if (isRecord(err) && err.code === "ENOENT") continue; throw new TicketError(`cannot load config ${cand}: ${errMsg(err)}`) }
  }
  return { template: DEFAULT_TEMPLATE, limits: DEFAULT_LIMITS }
}

const parseCodeLineCount = (body: string): { readonly codeLines: number | null; readonly deletionOnly: boolean; readonly deletionLineError: string | null } => {
  const lines = splitLines(body.replace(/```[\s\S]*?```|~~~[\s\S]*?~~~/g, " "))
  const sizeLine = lines.find((l) => l.trimStart().startsWith("Size:")) ?? null, delLine = lines.find((l) => /^[ \t]*Deletion-only:/i.test(l)) ?? null
  const combined = [sizeLine, delLine].filter((x): x is string => x !== null).join("\n")
  const negDel = /\b(?:not|non)[-\s]+deletion-only\b|^[ \t]*Deletion-only:[ \t]*no\b/im.test(combined)
  const deletionOnly = !negDel && ((delLine !== null && /^[ \t]*Deletion-only:[ \t]*yes\b/i.test(delLine)) || (sizeLine !== null && /\bdeletion-only\b/i.test(sizeLine)))
  if (deletionOnly) {
    const m = /\b(\d[\d,]*)\s+(?:kept|unwiring|edited)\s+(?:code\s+)?lines?\b/i.exec([sizeLine, delLine].filter(Boolean).join(" "))
    return m?.[1] ? { codeLines: Number.parseInt(m[1].replaceAll(",", ""), 10), deletionOnly: true, deletionLineError: null }
      : { codeLines: null, deletionOnly: true, deletionLineError: "deletion-only Size must name an explicit kept/unwiring line count" }
  }
  if (sizeLine === null) return { codeLines: null, deletionOnly: false, deletionLineError: null }
  const codeMatch = /(\d[\d,]*)\s+(?:code|runtime)\s+lines?\b/i.exec(sizeLine)
  if (codeMatch?.[1]) return { codeLines: Number.parseInt(codeMatch[1].replaceAll(",", ""), 10), deletionOnly: false, deletionLineError: null }
  const plainMatch = /(\d[\d,]*)\s+lines?\b/i.exec(sizeLine)
  if (plainMatch?.[1] && !/\d[\d,]*\s+proof\s+lines?\b/i.test(plainMatch[0])) return { codeLines: Number.parseInt(plainMatch[1].replaceAll(",", ""), 10), deletionOnly: false, deletionLineError: null }
  return { codeLines: null, deletionOnly: false, deletionLineError: null }
}

export function validateTicketBody(body: string, config: TicketsConfig, opts?: { readonly labels?: ReadonlyArray<string> }): TicketValidationResult {
  const status = templateStatus(body, config.template, []), missingSections: Array<string> = [], emptySections: Array<string> = [], errors: Array<string> = []
  for (const sec of config.template) {
    if (status[sec] === "missing") { missingSections.push(sec); errors.push(`template section '${sec}' is missing`) }
    else if (status[sec] === "empty") { emptySections.push(sec); errors.push(`template section '${sec}' is empty`) }
  }
  const isLarge = (opts?.labels ?? []).some((l) => l.trim().toLowerCase() === "type:large"), codeFiles = extractScope(body)
  const { codeLines, deletionOnly, deletionLineError } = parseCodeLineCount(body), { maxCodeFiles, maxCodeLines } = config.limits
  if (deletionLineError) errors.push(deletionLineError)
  if (!isLarge && !deletionOnly && codeFiles.length > maxCodeFiles) errors.push(`Scope In names ${codeFiles.length} code files, cap is ${maxCodeFiles}`)
  if (!isLarge && codeLines !== null && codeLines > maxCodeLines) errors.push(`Size names ${codeLines} code lines, cap is ${maxCodeLines}`)
  return { ok: errors.length === 0, missingSections, emptySections, codeFiles, codeLines, maxCodeFiles, maxCodeLines, errors }
}

const extractLabelNames = (raw: unknown): Array<string> => Array.isArray(raw) ? raw.map((i) => (typeof i === "string" ? i : isRecord(i) && typeof i.name === "string" ? i.name : null)).filter((x): x is string => x !== null) : []

const summarizeIssue = (raw: unknown): TicketSummary | null => {
  if (!isRecord(raw) || typeof raw.number !== "number" || typeof raw.title !== "string") return null
  const labels = extractLabelNames(raw.labels)
  let stage: string | null = null, priority: string | null = null, type: string | null = null
  for (const lbl of labels) {
    const [fam, sep, val] = partition1(lbl, ":"); if (!sep || !val) continue
    if (fam === "stage" && stage === null) stage = val; else if (fam === "priority" && priority === null) priority = val; else if (fam === "type" && type === null) type = val
  }
  return { number: raw.number, title: raw.title, state: typeof raw.state === "string" ? raw.state : "OPEN", labels, url: typeof raw.url === "string" ? raw.url : null, updatedAt: typeof raw.updatedAt === "string" ? raw.updatedAt : null, stage, priority, type }
}

const callGhJson = async (ghFn: GhFn, args: ReadonlyArray<string>): Promise<unknown> => {
  const [code, output] = await ghFn(args)
  if (code !== 0) throw new TicketError(`gh failed (exit ${code}): ${output.trim() || "unknown error"}`)
  try { return JSON.parse(output) } catch (err) { throw new TicketError(`invalid JSON from gh: ${errMsg(err)}`) }
}

export async function listTickets(opts: { readonly repo?: string; readonly labels?: ReadonlyArray<string>; readonly ghFn?: GhFn }) {
  const repo = opts.repo !== undefined ? validateRepo(opts.repo) : null, labels = parseLabels(opts.labels ?? [])
  const args = ["issue", "list", ...(repo !== null ? ["-R", repo] : []), ...labels.flatMap((l) => ["--label", l]), "--state", "open", "--json", "number,title,state,labels,url,updatedAt", "--limit", "100"]
  const raw = await callGhJson(opts.ghFn ?? defaultGhFn, args)
  if (!Array.isArray(raw)) throw new TicketError("invalid JSON from gh issue list: expected array")
  return { repo, labels, issues: raw.map(summarizeIssue).filter((x): x is TicketSummary => x !== null) }
}

export async function viewTicket(num: number, opts: { readonly repo?: string; readonly ghFn?: GhFn }): Promise<UnknownRecord> {
  if (!Number.isInteger(num) || num <= 0) throw new TicketError(`invalid issue number: ${num}`)
  const repo = opts.repo !== undefined ? validateRepo(opts.repo) : null
  const raw = await callGhJson(opts.ghFn ?? defaultGhFn, ["issue", "view", String(num), ...(repo !== null ? ["-R", repo] : []), "--json", "number,title,body,state,labels,comments,url,createdAt,updatedAt"])
  if (!isRecord(raw)) throw new TicketError("invalid JSON from gh issue view: expected object")
  return repo !== null ? { repo, ...raw } : raw
}

export async function getTicketStatus(opts: { readonly repo?: string; readonly ghFn?: GhFn }) {
  const listed = await listTickets({ repo: opts.repo, ghFn: opts.ghFn }), byStage: Record<string, number> = {}, byPriority: Record<string, number> = {}, byType: Record<string, number> = {}
  for (const i of listed.issues) { byStage[i.stage ?? "unlabeled"] = (byStage[i.stage ?? "unlabeled"] ?? 0) + 1; byPriority[i.priority ?? "none"] = (byPriority[i.priority ?? "none"] ?? 0) + 1; byType[i.type ?? "unlabeled"] = (byType[i.type ?? "unlabeled"] ?? 0) + 1 }
  return { repo: listed.repo, total: listed.issues.length, byStage, byPriority, byType, issues: listed.issues }
}

export async function openTicket(opts: { readonly repo: string; readonly title: string; readonly body: string; readonly labels?: ReadonlyArray<string>; readonly dryRun?: boolean; readonly config?: TicketsConfig; readonly configPath?: string; readonly cwd?: string; readonly ghFn?: GhFn }) {
  const repo = validateRepo(opts.repo), title = opts.title.replace(/\s+/g, " ").trim()
  if (!title) throw new TicketError("refused: title cannot be empty")
  const labels = parseLabels(opts.labels ?? []), config = opts.config ?? (await loadTicketsConfig(opts.configPath, opts.cwd)), validation = validateTicketBody(opts.body, config, { labels })
  if (!validation.ok) throw new TicketError(`refused: ${validation.errors.join("; ")}`)
  const args = ["issue", "create", "-R", repo, "--title", title, "--body", opts.body, ...(labels.length > 0 ? ["--label", labels.join(",")] : [])], command = ["gh", ...args]
  if (opts.dryRun) return { ok: true, dryRun: true, repo, title, labels, url: null as string | null, command, validation }
  const [code, output] = await (opts.ghFn ?? defaultGhFn)(args)
  if (code !== 0) throw new TicketError(`gh failed (exit ${code}): ${output.trim() || "unknown error"}`)
  return { ok: true, dryRun: false, repo, title, labels, url: output.trim() || null, command, validation }
}

export async function closeTicket(num: number, opts: { readonly repo: string; readonly comment?: string; readonly dryRun?: boolean; readonly ghFn?: GhFn }) {
  if (!Number.isInteger(num) || num <= 0) throw new TicketError(`invalid issue number: ${num}`)
  const repo = validateRepo(opts.repo), comment = opts.comment ?? null
  const args = ["issue", "close", String(num), "-R", repo, ...(comment !== null ? ["--comment", comment] : [])], command = ["gh", ...args]
  if (opts.dryRun) return { ok: true, dryRun: true, repo, number: num, comment, output: null as string | null, command }
  const [code, output] = await (opts.ghFn ?? defaultGhFn)(args)
  if (code !== 0) throw new TicketError(`gh failed (exit ${code}): ${output.trim() || "unknown error"}`)
  return { ok: true, dryRun: false, repo, number: num, comment, output: output.trim() || null, command }
}

const parseTicketFlags = (args: ReadonlyArray<string>, valueFlags: ReadonlySet<string>, boolFlags: ReadonlySet<string>) => {
  const values: Record<string, Array<string>> = {}, bools: Record<string, boolean> = {}, positional: Array<string> = []
  for (let i = 0; i < args.length; i += 1) {
    const arg = args[i]; if (arg === undefined) continue
    if (arg === "--") { for (const r of args.slice(i + 1)) positional.push(r); break }
    if (boolFlags.has(arg)) { bools[arg] = true; continue }
    if (arg.startsWith("--") && arg.includes("=")) { const eq = arg.indexOf("="), f = arg.slice(0, eq); if (!valueFlags.has(f)) throw new TicketError(`unknown flag: ${f}`); (values[f] ??= []).push(arg.slice(eq + 1)); continue }
    if (valueFlags.has(arg)) { if (i + 1 >= args.length) throw new TicketError(`missing value for ${arg}`); (values[arg] ??= []).push(args[++i]!); continue }
    if (arg.startsWith("-")) throw new TicketError(`unknown flag: ${arg}`)
    positional.push(arg)
  }
  return { values, bools, positional }
}
const firstVal = (f: ReturnType<typeof parseTicketFlags>, ...keys: ReadonlyArray<string>): string | undefined => { for (const k of keys) { const a = f.values[k]; if (a?.length) return a[a.length - 1] } }
const readBodyInput = async (bodyArg?: string, fileArg?: string, cwd?: string): Promise<string> => {
  if (bodyArg !== undefined && fileArg !== undefined) throw new TicketError("specify either --body or --file/--body-file, not both")
  if (bodyArg !== undefined) return bodyArg
  if (fileArg !== undefined) { const r = path.resolve(cwd ?? process.cwd(), fileArg); try { return await readFile(r, "utf8") } catch (err) { throw new TicketError(`cannot read body file ${r}: ${errMsg(err)}`) } }
  throw new TicketError("missing required --body or --file/--body-file")
}

export async function runTicketCli(argv: ReadonlyArray<string>, opts?: TicketRunOptions): Promise<TicketCliResult> {
  const [sub, ...rest] = argv
  if (!sub || sub === "help" || sub === "--help" || sub === "-h") {
    return { code: 0, stdout: "coord ticket\nUsage:\n  coord ticket list [--repo <owner/repo>] [--label <lbl>] [--json]\n  coord ticket view <num> [--repo <owner/repo>] [--json]\n  coord ticket status [--repo <owner/repo>] [--json]\n  coord ticket validate --body <text> | --file <path> [--config <tickets.json>] [--labels <lbls>] [--json]\n  coord ticket open --repo <owner/repo> --title <t> (--body <b> | --body-file <p>) [--labels <lbls>] [--dry-run] [--json]\n  coord ticket close <num> --repo <owner/repo> [--comment <c>] [--dry-run] [--json]" }
  }
  const ghFn = opts?.ghFn ?? defaultGhFn, cwd = opts?.cwd ?? process.cwd()
  try {
    if (sub === "list") {
      const f = parseTicketFlags(rest, new Set(["--repo", "--label", "--labels"]), new Set(["--json"]))
      if (f.positional.length > 0) throw new TicketError(`unexpected argument: ${f.positional[0]}`)
      const res = await listTickets({ repo: firstVal(f, "--repo"), labels: [...(f.values["--label"] ?? []), ...(f.values["--labels"] ?? [])], ghFn })
      return { code: 0, stdout: f.bools["--json"] ? JSON.stringify({ ok: true, repo: res.repo, labels: res.labels, count: res.issues.length, issues: res.issues }) : [...res.issues.map((i) => `#${i.number} [${i.labels.join(", ") || "-"}] ${i.title}`), `${res.issues.length} open issue(s)`].join("\n") }
    }
    if (sub === "view") {
      const f = parseTicketFlags(rest, new Set(["--repo"]), new Set(["--json"]))
      if (f.positional.length !== 1) throw new TicketError("coord ticket view requires exactly one <num> argument")
      const issue = await viewTicket(parsePositiveInt(f.positional[0]!, "issue number"), { repo: firstVal(f, "--repo"), ghFn })
      return { code: 0, stdout: f.bools["--json"] ? JSON.stringify(issue) : [`#${String(issue.number)} ${String(issue.title ?? "")}`, `State: ${String(issue.state ?? "")}`, `Labels: ${extractLabelNames(issue.labels).join(", ") || "none"}`, `URL: ${String(issue.url ?? "")}`, "", String(issue.body ?? "")].join("\n") }
    }
    if (sub === "status") {
      const f = parseTicketFlags(rest, new Set(["--repo"]), new Set(["--json"]))
      if (f.positional.length > 0) throw new TicketError(`unexpected argument: ${f.positional[0]}`)
      const res = await getTicketStatus({ repo: firstVal(f, "--repo"), ghFn })
      const fmtMap = (m: Readonly<Record<string, number>>) => Object.entries(m).sort(([a], [b]) => (a < b ? -1 : a > b ? 1 : 0)).map(([k, v]) => `${k}=${v}`).join(", ") || "none"
      return { code: 0, stdout: f.bools["--json"] ? JSON.stringify({ ok: true, ...res }) : [`repo: ${res.repo ?? "(current)"} | open: ${res.total}`, `stage: ${fmtMap(res.byStage)}`, `priority: ${fmtMap(res.byPriority)}`, `type: ${fmtMap(res.byType)}`].join("\n") }
    }
    if (sub === "validate") {
      const f = parseTicketFlags(rest, new Set(["--body", "--file", "--body-file", "--config", "--label", "--labels"]), new Set(["--json"]))
      if (f.positional.length > 0) throw new TicketError(`unexpected argument: ${f.positional[0]}`)
      const body = await readBodyInput(firstVal(f, "--body"), firstVal(f, "--file", "--body-file"), cwd), config = await loadTicketsConfig(firstVal(f, "--config") ?? opts?.configPath, cwd)
      const res = validateTicketBody(body, config, { labels: parseLabels([...(f.values["--label"] ?? []), ...(f.values["--labels"] ?? [])]) })
      if (f.bools["--json"]) return { code: res.ok ? 0 : 1, stdout: JSON.stringify(res) }
      return res.ok ? { code: 0, stdout: `VALID (files=${res.codeFiles.length}/${res.maxCodeFiles}, lines=${res.codeLines ?? "-"}/${res.maxCodeLines})` } : { code: 1, stderr: `INVALID: ${res.errors.join("; ")}` }
    }
    if (sub === "open") {
      const f = parseTicketFlags(rest, new Set(["--repo", "--title", "--body", "--body-file", "--file", "--labels", "--label", "--config"]), new Set(["--dry-run", "--json"]))
      if (f.positional.length > 0) throw new TicketError(`unexpected argument: ${f.positional[0]}`)
      const repo = firstVal(f, "--repo"), title = firstVal(f, "--title")
      if (!repo) throw new TicketError("coord ticket open requires --repo <owner/repo>")
      if (title === undefined) throw new TicketError("coord ticket open requires --title <t>")
      const res = await openTicket({ repo, title, body: await readBodyInput(firstVal(f, "--body"), firstVal(f, "--body-file", "--file"), cwd), labels: [...(f.values["--labels"] ?? []), ...(f.values["--label"] ?? [])], dryRun: Boolean(f.bools["--dry-run"]), configPath: firstVal(f, "--config") ?? opts?.configPath, cwd, ghFn })
      return { code: 0, stdout: f.bools["--json"] ? JSON.stringify(res) : res.dryRun ? `DRY-RUN open ${res.repo}: ${res.title}${res.labels.length ? ` [${res.labels.join(",")}]` : ""}` : res.url ?? `opened ${res.repo}: ${res.title}` }
    }
    if (sub === "close") {
      const f = parseTicketFlags(rest, new Set(["--repo", "--comment"]), new Set(["--dry-run", "--json"]))
      if (f.positional.length !== 1) throw new TicketError("coord ticket close requires exactly one <num> argument")
      const repo = firstVal(f, "--repo"); if (!repo) throw new TicketError("coord ticket close requires --repo <owner/repo>")
      const res = await closeTicket(parsePositiveInt(f.positional[0]!, "issue number"), { repo, comment: firstVal(f, "--comment"), dryRun: Boolean(f.bools["--dry-run"]), ghFn })
      return { code: 0, stdout: f.bools["--json"] ? JSON.stringify(res) : res.dryRun ? `DRY-RUN close ${res.repo}#${res.number}${res.comment ? ` (${res.comment})` : ""}` : res.output || `closed ${res.repo}#${res.number}` }
    }
    return { code: 1, stderr: `coord ticket: unknown subcommand ${sub}` }
  } catch (err) { return { code: err instanceof TicketError ? err.code : 1, stderr: `coord ticket ${sub}: ${errMsg(err)}` } }
}

if (import.meta.main) {
  const res = await runTicketCli(process.argv.slice(2))
  if (res.stdout !== undefined) console.log(res.stdout); if (res.stderr !== undefined) console.error(res.stderr); process.exit(res.code)
}
