import { readFile } from "node:fs/promises"
import os from "node:os"
import path from "node:path"
import { DEFAULT_TEMPLATE, extractScope, templateStatus } from "./start"
import { isRecord, partition1, REPO_RE, splitLines, type UnknownRecord } from "./util"

export { DEFAULT_TEMPLATE }

export type GhFn = (args: ReadonlyArray<string>) => Promise<readonly [number, string]>

export interface TicketsLimits {
  readonly maxCodeFiles: number
  readonly maxCodeLines: number
}

export interface TicketsConfig {
  readonly repos?: Readonly<Record<string, unknown>>
  readonly labels?: Readonly<Record<string, ReadonlyArray<string>>>
  readonly template: ReadonlyArray<string>
  readonly openOnlySections?: ReadonlyArray<string>
  readonly limits: TicketsLimits
}

export interface TicketValidationResult {
  readonly ok: boolean
  readonly missingSections: ReadonlyArray<string>
  readonly emptySections: ReadonlyArray<string>
  readonly codeFiles: ReadonlyArray<string>
  readonly codeLines: number | null
  readonly maxCodeFiles: number
  readonly maxCodeLines: number
  readonly errors: ReadonlyArray<string>
}

export interface TicketSummary {
  readonly number: number
  readonly title: string
  readonly state: string
  readonly labels: ReadonlyArray<string>
  readonly url: string | null
  readonly updatedAt: string | null
  readonly stage: string | null
  readonly priority: string | null
  readonly type: string | null
}

export interface TicketCliResult {
  readonly code: number
  readonly stdout?: string
  readonly stderr?: string
}

export interface TicketRunOptions {
  readonly ghFn?: GhFn
  readonly configPath?: string
  readonly cwd?: string
}

export class TicketError extends Error {
  readonly code: number
  constructor(message: string, code = 1) {
    super(message)
    this.name = "TicketError"
    this.code = code
  }
}

const DEFAULT_LIMITS: TicketsLimits = { maxCodeFiles: 3, maxCodeLines: 150 }
const FENCED_RE = /```[\s\S]*?```|~~~[\s\S]*?~~~/g
const errMsg = (err: unknown): string => (err instanceof Error ? err.message : String(err))

export const defaultGhFn: GhFn = async (args) => {
  try {
    const proc = Bun.spawn(["gh", ...args], { stdout: "pipe", stderr: "pipe" })
    const [stdout, stderr, code] = await Promise.all([
      new Response(proc.stdout).text(),
      new Response(proc.stderr).text(),
      proc.exited
    ])
    return [code, code === 0 ? stdout : (stderr.trim() || stdout.trim())] as const
  } catch (err) {
    return [1, errMsg(err)] as const
  }
}

const parsePositiveInt = (raw: string, label: string): number => {
  if (!/^[1-9][0-9]*$/.test(raw.trim())) {
    throw new TicketError(`invalid ${label} ${JSON.stringify(raw)}, expected positive integer`, 1)
  }
  return Number.parseInt(raw.trim(), 10)
}

const validateRepo = (repo: string): string => {
  const trimmed = repo.trim()
  if (!REPO_RE.test(trimmed)) {
    throw new TicketError(`invalid --repo ${JSON.stringify(repo)}, expected owner/repo`, 1)
  }
  return trimmed
}

const parseLabels = (raw: ReadonlyArray<string>): Array<string> => {
  const out: Array<string> = []
  for (const entry of raw) {
    for (const part of entry.split(",")) {
      const trimmed = part.trim()
      if (trimmed && !out.includes(trimmed)) out.push(trimmed)
    }
  }
  return out
}

const parseTicketsConfigObject = (parsed: unknown, source: string): TicketsConfig => {
  if (!isRecord(parsed)) throw new TicketError(`invalid tickets config ${source}: expected JSON object`, 1)
  const rawTemplate = parsed.template
  if (!Array.isArray(rawTemplate) || rawTemplate.length === 0 || !rawTemplate.every((s) => typeof s === "string" && s.trim().length > 0)) {
    throw new TicketError(`invalid tickets config ${source}: template must be a non-empty array of strings`, 1)
  }
  const rawLimits = isRecord(parsed.limits) ? parsed.limits : {}
  const maxCodeFiles = typeof rawLimits.maxCodeFiles === "number" && Number.isInteger(rawLimits.maxCodeFiles) && rawLimits.maxCodeFiles > 0
    ? rawLimits.maxCodeFiles
    : DEFAULT_LIMITS.maxCodeFiles
  const maxCodeLines = typeof rawLimits.maxCodeLines === "number" && Number.isInteger(rawLimits.maxCodeLines) && rawLimits.maxCodeLines > 0
    ? rawLimits.maxCodeLines
    : DEFAULT_LIMITS.maxCodeLines
  return {
    repos: isRecord(parsed.repos) ? parsed.repos : undefined,
    labels: isRecord(parsed.labels) ? (parsed.labels as Readonly<Record<string, ReadonlyArray<string>>>) : undefined,
    template: rawTemplate,
    openOnlySections: Array.isArray(parsed.openOnlySections)
      ? parsed.openOnlySections.filter((s): s is string => typeof s === "string")
      : undefined,
    limits: { maxCodeFiles, maxCodeLines }
  }
}

export async function loadTicketsConfig(configPath?: string, cwd?: string): Promise<TicketsConfig> {
  const baseCwd = cwd ?? process.cwd()
  if (configPath !== undefined) {
    const resolved = path.resolve(baseCwd, configPath)
    let raw: string
    try {
      raw = await readFile(resolved, "utf8")
    } catch (err) {
      throw new TicketError(`cannot read config ${resolved}: ${errMsg(err)}`, 1)
    }
    let parsed: unknown
    try {
      parsed = JSON.parse(raw)
    } catch (err) {
      throw new TicketError(`invalid JSON in config ${resolved}: ${errMsg(err)}`, 1)
    }
    return parseTicketsConfigObject(parsed, resolved)
  }
  const candidates = [
    process.env.COORDQ_TICKETS_CONFIG,
    path.resolve(baseCwd, "coordinator", "config", "tickets.json"),
    path.resolve(import.meta.dir, "..", "..", "config", "tickets.json"),
    path.join(os.homedir(), ".coordinator", "tickets.json")
  ].filter((c): c is string => Boolean(c))

  for (const candidate of candidates) {
    try {
      const raw = await readFile(candidate, "utf8")
      return parseTicketsConfigObject(JSON.parse(raw), candidate)
    } catch (err) {
      if (isRecord(err) && err.code === "ENOENT") continue
      throw new TicketError(`cannot load config ${candidate}: ${errMsg(err)}`, 1)
    }
  }
  return { template: DEFAULT_TEMPLATE, limits: DEFAULT_LIMITS }
}

const parseCodeLineCount = (body: string): { readonly codeLines: number | null; readonly deletionOnly: boolean; readonly deletionLineError: string | null } => {
  const unscoped = body.replace(FENCED_RE, " ")
  const lines = splitLines(unscoped)
  const sizeLine = lines.find((line) => line.trimStart().startsWith("Size:")) ?? null
  const delLine = lines.find((line) => /^[ \t]*Deletion-only:/i.test(line)) ?? null
  const combinedDel = [sizeLine, delLine].filter((x): x is string => x !== null).join("\n")
  const negDel = /\b(?:not|non)[-\s]+deletion-only\b|^[ \t]*Deletion-only:[ \t]*no\b/im.test(combinedDel)
  const deletionOnly = !negDel && (
    (delLine !== null && /^[ \t]*Deletion-only:[ \t]*yes\b/i.test(delLine)) ||
    (sizeLine !== null && /\bdeletion-only\b/i.test(sizeLine))
  )

  if (deletionOnly) {
    const unwireSrc = [sizeLine, delLine].filter((x): x is string => x !== null).join(" ")
    const m = /\b(\d[\d,]*)\s+(?:kept|unwiring|edited)\s+(?:code\s+)?lines?\b/i.exec(unwireSrc)
    if (!m?.[1]) {
      return { codeLines: null, deletionOnly: true, deletionLineError: "deletion-only Size must name an explicit kept/unwiring line count" }
    }
    return { codeLines: Number.parseInt(m[1].replaceAll(",", ""), 10), deletionOnly: true, deletionLineError: null }
  }

  if (sizeLine === null) return { codeLines: null, deletionOnly: false, deletionLineError: null }
  const codeMatch = /(\d[\d,]*)\s+(?:code|runtime)\s+lines?\b/i.exec(sizeLine)
  if (codeMatch?.[1]) {
    return { codeLines: Number.parseInt(codeMatch[1].replaceAll(",", ""), 10), deletionOnly: false, deletionLineError: null }
  }
  const plainMatch = /(\d[\d,]*)\s+lines?\b/i.exec(sizeLine)
  if (plainMatch?.[1] && !/\d[\d,]*\s+proof\s+lines?\b/i.test(plainMatch[0])) {
    return { codeLines: Number.parseInt(plainMatch[1].replaceAll(",", ""), 10), deletionOnly: false, deletionLineError: null }
  }
  return { codeLines: null, deletionOnly: false, deletionLineError: null }
}

export function validateTicketBody(
  body: string,
  config: TicketsConfig,
  opts?: { readonly labels?: ReadonlyArray<string> }
): TicketValidationResult {
  const status = templateStatus(body, config.template, [])
  const missingSections: Array<string> = []
  const emptySections: Array<string> = []
  const errors: Array<string> = []

  for (const section of config.template) {
    const state = status[section]
    if (state === "missing") {
      missingSections.push(section)
      errors.push(`template section '${section}' is missing`)
    } else if (state === "empty") {
      emptySections.push(section)
      errors.push(`template section '${section}' is empty`)
    }
  }

  const labels = (opts?.labels ?? []).map((l) => l.trim().toLowerCase())
  const isLarge = labels.includes("type:large")
  const codeFiles = extractScope(body)
  const { codeLines, deletionOnly, deletionLineError } = parseCodeLineCount(body)
  const { maxCodeFiles, maxCodeLines } = config.limits

  if (deletionLineError) errors.push(deletionLineError)
  if (!isLarge && !deletionOnly && codeFiles.length > maxCodeFiles) {
    errors.push(`Scope In names ${codeFiles.length} code files, cap is ${maxCodeFiles}`)
  }
  if (!isLarge && codeLines !== null && codeLines > maxCodeLines) {
    errors.push(`Size names ${codeLines} code lines, cap is ${maxCodeLines}`)
  }

  return {
    ok: errors.length === 0,
    missingSections,
    emptySections,
    codeFiles,
    codeLines,
    maxCodeFiles,
    maxCodeLines,
    errors
  }
}

const extractLabelNames = (raw: unknown): Array<string> => {
  if (!Array.isArray(raw)) return []
  const out: Array<string> = []
  for (const item of raw) {
    if (typeof item === "string") out.push(item)
    else if (isRecord(item) && typeof item.name === "string") out.push(item.name)
  }
  return out
}

const summarizeIssue = (raw: unknown): TicketSummary | null => {
  if (!isRecord(raw) || typeof raw.number !== "number" || typeof raw.title !== "string") return null
  const labels = extractLabelNames(raw.labels)
  let stage: string | null = null
  let priority: string | null = null
  let type: string | null = null
  for (const lbl of labels) {
    const [fam, sep, val] = partition1(lbl, ":")
    if (!sep || !val) continue
    if (fam === "stage" && stage === null) stage = val
    else if (fam === "priority" && priority === null) priority = val
    else if (fam === "type" && type === null) type = val
  }
  return {
    number: raw.number,
    title: raw.title,
    state: typeof raw.state === "string" ? raw.state : "OPEN",
    labels,
    url: typeof raw.url === "string" ? raw.url : null,
    updatedAt: typeof raw.updatedAt === "string" ? raw.updatedAt : null,
    stage,
    priority,
    type
  }
}

const callGhJson = async (ghFn: GhFn, args: ReadonlyArray<string>): Promise<unknown> => {
  const [code, output] = await ghFn(args)
  if (code !== 0) {
    throw new TicketError(`gh failed (exit ${code}): ${output.trim() || "unknown error"}`, 1)
  }
  try {
    return JSON.parse(output)
  } catch (err) {
    throw new TicketError(`invalid JSON from gh: ${errMsg(err)}`, 1)
  }
}

export async function listTickets(opts: {
  readonly repo?: string
  readonly labels?: ReadonlyArray<string>
  readonly ghFn?: GhFn
}): Promise<{ readonly repo: string | null; readonly labels: ReadonlyArray<string>; readonly issues: ReadonlyArray<TicketSummary> }> {
  const repo = opts.repo !== undefined ? validateRepo(opts.repo) : null
  const labels = parseLabels(opts.labels ?? [])
  const args = ["issue", "list"]
  if (repo !== null) args.push("-R", repo)
  for (const lbl of labels) args.push("--label", lbl)
  args.push("--state", "open", "--json", "number,title,state,labels,url,updatedAt", "--limit", "100")

  const raw = await callGhJson(opts.ghFn ?? defaultGhFn, args)
  if (!Array.isArray(raw)) throw new TicketError("invalid JSON from gh issue list: expected array", 1)
  const issues = raw.map(summarizeIssue).filter((x): x is TicketSummary => x !== null)
  return { repo, labels, issues }
}

export async function viewTicket(
  num: number,
  opts: { readonly repo?: string; readonly ghFn?: GhFn }
): Promise<UnknownRecord> {
  if (!Number.isInteger(num) || num <= 0) throw new TicketError(`invalid issue number: ${num}`, 1)
  const repo = opts.repo !== undefined ? validateRepo(opts.repo) : null
  const args = ["issue", "view", String(num)]
  if (repo !== null) args.push("-R", repo)
  args.push("--json", "number,title,body,state,labels,comments,url,createdAt,updatedAt")

  const raw = await callGhJson(opts.ghFn ?? defaultGhFn, args)
  if (!isRecord(raw)) throw new TicketError("invalid JSON from gh issue view: expected object", 1)
  return repo !== null ? { repo, ...raw } : raw
}

export async function getTicketStatus(opts: {
  readonly repo?: string
  readonly ghFn?: GhFn
}): Promise<{
  readonly repo: string | null
  readonly total: number
  readonly byStage: Readonly<Record<string, number>>
  readonly byPriority: Readonly<Record<string, number>>
  readonly byType: Readonly<Record<string, number>>
  readonly issues: ReadonlyArray<TicketSummary>
}> {
  const listed = await listTickets({ repo: opts.repo, ghFn: opts.ghFn })
  const byStage: Record<string, number> = {}
  const byPriority: Record<string, number> = {}
  const byType: Record<string, number> = {}
  for (const issue of listed.issues) {
    const st = issue.stage ?? "unlabeled"
    byStage[st] = (byStage[st] ?? 0) + 1
    const pr = issue.priority ?? "none"
    byPriority[pr] = (byPriority[pr] ?? 0) + 1
    const ty = issue.type ?? "unlabeled"
    byType[ty] = (byType[ty] ?? 0) + 1
  }
  return { repo: listed.repo, total: listed.issues.length, byStage, byPriority, byType, issues: listed.issues }
}

export async function openTicket(opts: {
  readonly repo: string
  readonly title: string
  readonly body: string
  readonly labels?: ReadonlyArray<string>
  readonly dryRun?: boolean
  readonly config?: TicketsConfig
  readonly configPath?: string
  readonly cwd?: string
  readonly ghFn?: GhFn
}): Promise<{
  readonly ok: boolean
  readonly dryRun: boolean
  readonly repo: string
  readonly title: string
  readonly labels: ReadonlyArray<string>
  readonly url: string | null
  readonly command: ReadonlyArray<string>
  readonly validation: TicketValidationResult
}> {
  const repo = validateRepo(opts.repo)
  const title = opts.title.replace(/\s+/g, " ").trim()
  if (!title) throw new TicketError("refused: title cannot be empty", 1)
  const labels = parseLabels(opts.labels ?? [])
  const config = opts.config ?? (await loadTicketsConfig(opts.configPath, opts.cwd))
  const validation = validateTicketBody(opts.body, config, { labels })
  if (!validation.ok) {
    throw new TicketError(`refused: ${validation.errors.join("; ")}`, 1)
  }

  const args = ["issue", "create", "-R", repo, "--title", title, "--body", opts.body]
  if (labels.length > 0) args.push("--label", labels.join(","))
  const command = ["gh", ...args]

  if (opts.dryRun) {
    return { ok: true, dryRun: true, repo, title, labels, url: null, command, validation }
  }

  const [code, output] = await (opts.ghFn ?? defaultGhFn)(args)
  if (code !== 0) {
    throw new TicketError(`gh failed (exit ${code}): ${output.trim() || "unknown error"}`, 1)
  }
  return { ok: true, dryRun: false, repo, title, labels, url: output.trim() || null, command, validation }
}

export async function closeTicket(
  num: number,
  opts: {
    readonly repo: string
    readonly comment?: string
    readonly dryRun?: boolean
    readonly ghFn?: GhFn
  }
): Promise<{
  readonly ok: boolean
  readonly dryRun: boolean
  readonly repo: string
  readonly number: number
  readonly comment: string | null
  readonly output: string | null
  readonly command: ReadonlyArray<string>
}> {
  if (!Number.isInteger(num) || num <= 0) throw new TicketError(`invalid issue number: ${num}`, 1)
  const repo = validateRepo(opts.repo)
  const comment = opts.comment !== undefined ? opts.comment : null
  const args = ["issue", "close", String(num), "-R", repo]
  if (comment !== null) args.push("--comment", comment)
  const command = ["gh", ...args]

  if (opts.dryRun) {
    return { ok: true, dryRun: true, repo, number: num, comment, output: null, command }
  }

  const [code, output] = await (opts.ghFn ?? defaultGhFn)(args)
  if (code !== 0) {
    throw new TicketError(`gh failed (exit ${code}): ${output.trim() || "unknown error"}`, 1)
  }
  return { ok: true, dryRun: false, repo, number: num, comment, output: output.trim() || null, command }
}

interface ParsedTicketFlags {
  readonly values: Record<string, Array<string>>
  readonly bools: Record<string, boolean>
  readonly positional: Array<string>
}

const parseTicketFlags = (
  args: ReadonlyArray<string>,
  valueFlags: ReadonlySet<string>,
  boolFlags: ReadonlySet<string>
): ParsedTicketFlags => {
  const values: Record<string, Array<string>> = {}
  const bools: Record<string, boolean> = {}
  const positional: Array<string> = []

  for (let i = 0; i < args.length; i += 1) {
    const arg = args[i]
    if (arg === undefined) continue
    if (arg === "--") {
      for (const rest of args.slice(i + 1)) positional.push(rest)
      break
    }
    if (boolFlags.has(arg)) {
      bools[arg] = true
      continue
    }
    if (arg.startsWith("--") && arg.includes("=")) {
      const eq = arg.indexOf("=")
      const flag = arg.slice(0, eq)
      const val = arg.slice(eq + 1)
      if (!valueFlags.has(flag)) throw new TicketError(`unknown flag: ${flag}`, 1)
      ;(values[flag] ??= []).push(val)
      continue
    }
    if (valueFlags.has(arg)) {
      if (i + 1 >= args.length) throw new TicketError(`missing value for ${arg}`, 1)
      ;(values[arg] ??= []).push(args[i + 1]!)
      i += 1
      continue
    }
    if (arg.startsWith("-")) throw new TicketError(`unknown flag: ${arg}`, 1)
    positional.push(arg)
  }

  return { values, bools, positional }
}

const firstVal = (f: ParsedTicketFlags, ...keys: ReadonlyArray<string>): string | undefined => {
  for (const k of keys) {
    const arr = f.values[k]
    if (arr && arr.length > 0) return arr[arr.length - 1]
  }
  return undefined
}

const readBodyInput = async (
  bodyArg: string | undefined,
  fileArg: string | undefined,
  cwd?: string
): Promise<string> => {
  if (bodyArg !== undefined && fileArg !== undefined) {
    throw new TicketError("specify either --body or --file/--body-file, not both", 1)
  }
  if (bodyArg !== undefined) return bodyArg
  if (fileArg !== undefined) {
    const resolved = path.resolve(cwd ?? process.cwd(), fileArg)
    try {
      return await readFile(resolved, "utf8")
    } catch (err) {
      throw new TicketError(`cannot read body file ${resolved}: ${errMsg(err)}`, 1)
    }
  }
  throw new TicketError("missing required --body or --file/--body-file", 1)
}

const formatTicketHelp = (): string => [
  "coord ticket",
  "Usage:",
  "  coord ticket list [--repo <owner/repo>] [--label <lbl>] [--json]",
  "  coord ticket view <num> [--repo <owner/repo>] [--json]",
  "  coord ticket status [--repo <owner/repo>] [--json]",
  "  coord ticket validate --body <text> | --file <path> [--config <tickets.json>] [--labels <lbls>] [--json]",
  "  coord ticket open --repo <owner/repo> --title <t> (--body <b> | --body-file <p>) [--labels <lbls>] [--dry-run] [--json]",
  "  coord ticket close <num> --repo <owner/repo> [--comment <c>] [--dry-run] [--json]"
].join("\n")

export async function runTicketCli(
  argv: ReadonlyArray<string>,
  opts?: TicketRunOptions
): Promise<TicketCliResult> {
  const [sub, ...rest] = argv
  if (!sub || sub === "help" || sub === "--help" || sub === "-h") {
    return { code: 0, stdout: formatTicketHelp() }
  }

  const ghFn = opts?.ghFn ?? defaultGhFn
  const cwd = opts?.cwd ?? process.cwd()

  try {
    if (sub === "list") {
      const f = parseTicketFlags(rest, new Set(["--repo", "--label", "--labels"]), new Set(["--json"]))
      if (f.positional.length > 0) throw new TicketError(`unexpected argument: ${f.positional[0]}`, 1)
      const labels = [...(f.values["--label"] ?? []), ...(f.values["--labels"] ?? [])]
      const res = await listTickets({ repo: firstVal(f, "--repo"), labels, ghFn })
      if (f.bools["--json"]) {
        return { code: 0, stdout: JSON.stringify({ ok: true, repo: res.repo, labels: res.labels, count: res.issues.length, issues: res.issues }) }
      }
      const lines = res.issues.map((i) => `#${i.number} [${i.labels.join(", ") || "-"}] ${i.title}`)
      lines.push(`${res.issues.length} open issue(s)`)
      return { code: 0, stdout: lines.join("\n") }
    }

    if (sub === "view") {
      const f = parseTicketFlags(rest, new Set(["--repo"]), new Set(["--json"]))
      if (f.positional.length !== 1) throw new TicketError("coord ticket view requires exactly one <num> argument", 1)
      const num = parsePositiveInt(f.positional[0]!, "issue number")
      const issue = await viewTicket(num, { repo: firstVal(f, "--repo"), ghFn })
      if (f.bools["--json"]) return { code: 0, stdout: JSON.stringify(issue) }
      const labels = extractLabelNames(issue.labels)
      return {
        code: 0,
        stdout: [
          `#${String(issue.number)} ${String(issue.title ?? "")}`,
          `State: ${String(issue.state ?? "")}`,
          `Labels: ${labels.join(", ") || "none"}`,
          `URL: ${String(issue.url ?? "")}`,
          "",
          String(issue.body ?? "")
        ].join("\n")
      }
    }

    if (sub === "status") {
      const f = parseTicketFlags(rest, new Set(["--repo"]), new Set(["--json"]))
      if (f.positional.length > 0) throw new TicketError(`unexpected argument: ${f.positional[0]}`, 1)
      const res = await getTicketStatus({ repo: firstVal(f, "--repo"), ghFn })
      if (f.bools["--json"]) return { code: 0, stdout: JSON.stringify({ ok: true, ...res }) }
      const fmtMap = (m: Readonly<Record<string, number>>) =>
        Object.entries(m).sort(([a], [b]) => (a < b ? -1 : a > b ? 1 : 0)).map(([k, v]) => `${k}=${v}`).join(", ") || "none"
      return {
        code: 0,
        stdout: [
          `repo: ${res.repo ?? "(current)"} | open: ${res.total}`,
          `stage: ${fmtMap(res.byStage)}`,
          `priority: ${fmtMap(res.byPriority)}`,
          `type: ${fmtMap(res.byType)}`
        ].join("\n")
      }
    }

    if (sub === "validate") {
      const f = parseTicketFlags(
        rest,
        new Set(["--body", "--file", "--body-file", "--config", "--label", "--labels"]),
        new Set(["--json"])
      )
      if (f.positional.length > 0) throw new TicketError(`unexpected argument: ${f.positional[0]}`, 1)
      const body = await readBodyInput(firstVal(f, "--body"), firstVal(f, "--file", "--body-file"), cwd)
      const config = await loadTicketsConfig(firstVal(f, "--config") ?? opts?.configPath, cwd)
      const labels = parseLabels([...(f.values["--label"] ?? []), ...(f.values["--labels"] ?? [])])
      const result = validateTicketBody(body, config, { labels })
      if (f.bools["--json"]) {
        return { code: result.ok ? 0 : 1, stdout: JSON.stringify(result) }
      }
      if (result.ok) {
        return {
          code: 0,
          stdout: `VALID (files=${result.codeFiles.length}/${result.maxCodeFiles}, lines=${result.codeLines ?? "-"}/${result.maxCodeLines})`
        }
      }
      return { code: 1, stderr: `INVALID: ${result.errors.join("; ")}` }
    }

    if (sub === "open") {
      const f = parseTicketFlags(
        rest,
        new Set(["--repo", "--title", "--body", "--body-file", "--file", "--labels", "--label", "--config"]),
        new Set(["--dry-run", "--json"])
      )
      if (f.positional.length > 0) throw new TicketError(`unexpected argument: ${f.positional[0]}`, 1)
      const repo = firstVal(f, "--repo")
      if (!repo) throw new TicketError("coord ticket open requires --repo <owner/repo>", 1)
      const title = firstVal(f, "--title")
      if (title === undefined) throw new TicketError("coord ticket open requires --title <t>", 1)
      const body = await readBodyInput(firstVal(f, "--body"), firstVal(f, "--body-file", "--file"), cwd)
      const labels = [...(f.values["--labels"] ?? []), ...(f.values["--label"] ?? [])]
      const res = await openTicket({
        repo,
        title,
        body,
        labels,
        dryRun: Boolean(f.bools["--dry-run"]),
        configPath: firstVal(f, "--config") ?? opts?.configPath,
        cwd,
        ghFn
      })
      if (f.bools["--json"]) return { code: 0, stdout: JSON.stringify(res) }
      if (res.dryRun) {
        return { code: 0, stdout: `DRY-RUN open ${res.repo}: ${res.title}${res.labels.length ? ` [${res.labels.join(",")}]` : ""}` }
      }
      return { code: 0, stdout: res.url ?? `opened ${res.repo}: ${res.title}` }
    }

    if (sub === "close") {
      const f = parseTicketFlags(rest, new Set(["--repo", "--comment"]), new Set(["--dry-run", "--json"]))
      if (f.positional.length !== 1) throw new TicketError("coord ticket close requires exactly one <num> argument", 1)
      const num = parsePositiveInt(f.positional[0]!, "issue number")
      const repo = firstVal(f, "--repo")
      if (!repo) throw new TicketError("coord ticket close requires --repo <owner/repo>", 1)
      const res = await closeTicket(num, {
        repo,
        comment: firstVal(f, "--comment"),
        dryRun: Boolean(f.bools["--dry-run"]),
        ghFn
      })
      if (f.bools["--json"]) return { code: 0, stdout: JSON.stringify(res) }
      if (res.dryRun) {
        return { code: 0, stdout: `DRY-RUN close ${res.repo}#${res.number}${res.comment ? ` (${res.comment})` : ""}` }
      }
      return { code: 0, stdout: res.output || `closed ${res.repo}#${res.number}` }
    }

    return { code: 1, stderr: `coord ticket: unknown subcommand ${sub}` }
  } catch (err) {
    if (err instanceof TicketError) return { code: err.code, stderr: `coord ticket ${sub}: ${err.message}` }
    return { code: 1, stderr: `coord ticket ${sub}: ${errMsg(err)}` }
  }
}

if (import.meta.main) {
  const res = await runTicketCli(process.argv.slice(2))
  if (res.stdout !== undefined) console.log(res.stdout)
  if (res.stderr !== undefined) console.error(res.stderr)
  process.exit(res.code)
}
