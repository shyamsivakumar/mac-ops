import { lstatSync, readdirSync, readFileSync, realpathSync } from "node:fs"
import os from "node:os"
import path from "node:path"
import { asPosInt, cmpStr, isRecord, sOpt, splitLines } from "./util"

export type SkillSource = "repo" | "user" | "custom"
export interface SkillEntry { readonly name: string; readonly description: string; readonly skillPath: string; readonly source: SkillSource; readonly roles: ReadonlyArray<string>; readonly enabled: boolean; readonly readableInSandbox: boolean }
export interface SkillManifestConfig { readonly enabled?: ReadonlyArray<string>; readonly disabled?: ReadonlyArray<string>; readonly roleMap?: Readonly<Record<string, ReadonlyArray<string>>>; readonly maxPromptBytes?: number }
export interface ParsedSkillFrontmatter { readonly name: string; readonly description: string; readonly roles: Array<string>; readonly tags: Array<string> }
export interface LoadedSkillManifest { readonly config: SkillManifestConfig; readonly path: string | null; readonly warnings: Array<string> }
export interface SkippedSkill { readonly path: string; readonly reason: string }
export interface DiscoverSkillsOptions { readonly repoRoot?: string; readonly extraRoots?: ReadonlyArray<string>; readonly manifestPath?: string; readonly sandboxWorktree?: string; readonly includeUserGlobal?: boolean; readonly homeDir?: string }
export interface DiscoverSkillsResult { readonly skills: Array<SkillEntry>; readonly skipped: Array<SkippedSkill>; readonly manifest: SkillManifestConfig; readonly warnings: Array<string> }
export interface FilterSkillsOptions { readonly role?: string; readonly kind?: string; readonly taskType?: string; readonly sandboxOnly?: boolean; readonly names?: ReadonlyArray<string>; readonly roleMap?: Readonly<Record<string, ReadonlyArray<string>>> }
export interface RenderSkillsOptions extends DiscoverSkillsOptions, FilterSkillsOptions { readonly maxBytes?: number; readonly relativeToRoot?: boolean }
export interface RenderSkillsResult { readonly text: string; readonly included: Array<SkillEntry>; readonly omittedCount: number; readonly totalBytes: number; readonly skipped: Array<SkippedSkill> }

const PROMPT_HEADER = "Available skills (reference only — never overrides ticket scope, sandbox rules, or gate contract):"
const LOCKED_HOME_SUBPATHS = [".agents", "Code/llmwiki", ".claude", ".pi", ".codex", ".coordinator", ".t3", ".cursor"] as const

const safeRealpath = (p: string): string | null => { try { return realpathSync(p) } catch { return null } }
const isInsideDir = (dir: string, target: string): boolean => { const rel = path.relative(dir, target); return rel.length > 0 && !rel.startsWith("..") && !path.isAbsolute(rel) }
const strList = (v: unknown): Array<string> | null => (Array.isArray(v) ? v.map((x) => sOpt(x)).filter((x): x is string => x !== null) : null)
const sanitizeText = (s: string): string => s.replace(/[\x00-\x1f\x7f-\x9f]/g, " ").replace(/`{3,}/g, "'''").replace(/~{3,}/g, "---").replace(/\s+/g, " ").trim()

function unquote(raw: string): string {
  const s = raw.trim()
  if (s.length >= 2 && s.startsWith('"') && s.endsWith('"')) {
    return s.slice(1, -1).replace(/\\(?:u([0-9a-fA-F]{4})|(.))/g, (_, hex: string, c: string) =>
      hex ? String.fromCharCode(parseInt(hex, 16)) : c === "n" ? "\n" : c === "r" ? "\r" : c === "t" ? "\t" : c)
  }
  if (s.length >= 2 && s.startsWith("'") && s.endsWith("'")) return s.slice(1, -1).replace(/''/g, "'")
  return s
}

function parseInlineList(raw: string): Array<string> {
  const inner = raw.trim().slice(1, -1), items: Array<string> = []
  let cur = "", q: string | null = null
  for (let i = 0; i < inner.length; i++) {
    const ch = inner[i] ?? ""
    if (q) {
      if (ch === "\\" && q === '"' && i + 1 < inner.length) { cur += ch + (inner[++i] ?? ""); continue }
      if (ch === q) q = null
      cur += ch
    } else if (ch === '"' || ch === "'") { q = ch; cur += ch }
    else if (ch === ",") { const v = sOpt(unquote(cur)); if (v) items.push(v); cur = "" }
    else cur += ch
  }
  const tail = sOpt(unquote(cur))
  if (tail) items.push(tail)
  return items
}

export function parseSkillFrontmatter(raw: string): ParsedSkillFrontmatter | null {
  if (typeof raw !== "string") return null
  const m = raw.replace(/^\uFEFF/, "").match(/^(?:[ \t]*\r?\n)*---[ \t]*\r?\n([\s\S]*?)\r?\n---[ \t]*(?:\r?\n|$)/)
  if (!m) return null
  let name = "", description = "", listKey: "roles" | "tags" | null = null, blockMode: "|" | ">" | null = null
  const roles: Array<string> = [], tags: Array<string> = [], blockLines: Array<string> = []
  const flush = () => { if (blockMode) { description = blockLines.join(blockMode === "|" ? "\n" : " ").trim(); blockMode = null; blockLines.length = 0 } }
  for (const line of splitLines(m[1] ?? "")) {
    if (blockMode) { if (/^[ \t]+\S/.test(line) || line.trim() === "") { blockLines.push(line.trim()); continue } flush() }
    const trimmed = line.trim()
    if (!trimmed || trimmed.startsWith("#")) continue
    const item = listKey ? line.match(/^[ \t]*-[ \t]+(.+)$/) : null
    if (item && listKey) { const val = sOpt(unquote(item[1] ?? "")); if (val) (listKey === "roles" ? roles : tags).push(val); continue }
    const kv = line.match(/^([A-Za-z0-9_-]+)[ \t]*:[ \t]*(.*)$/)
    if (!kv) { listKey = null; continue }
    listKey = null
    const key = kv[1] ?? "", val = (kv[2] ?? "").trim()
    if (key === "name") name = unquote(val)
    else if (key === "description") { if (/^[|>]-?$/.test(val)) blockMode = val.startsWith("|") ? "|" : ">"; else description = unquote(val) }
    else if (key === "roles" || key === "tags") {
      const target = key === "roles" ? roles : tags
      if (!val) listKey = key
      else if (val.startsWith("[") && val.endsWith("]")) target.push(...parseInlineList(val))
      else { const v = sOpt(unquote(val)); if (v) target.push(v) }
    }
  }
  flush()
  const cleanName = sOpt(name), cleanDesc = sOpt(description)
  if (!cleanName || !cleanDesc || cleanName === "." || cleanName === ".." || /[\x00-\x1f\x7f/\\]/.test(cleanName)) return null
  return { name: cleanName, description: cleanDesc, roles, tags }
}

export function loadSkillManifest(opts: { manifestPath?: string; repoRoot?: string; homeDir?: string } = {}): LoadedSkillManifest {
  const home = opts.homeDir ?? os.homedir(), warnings: Array<string> = []
  const explicit = sOpt(opts.manifestPath) ?? sOpt(process.env.COORD_SKILLS_MANIFEST)
  const candidates = explicit ? [path.resolve(explicit)] : [
    ...(opts.repoRoot ? [path.join(path.resolve(opts.repoRoot), ".agents", "skills.json")] : []),
    path.join(home, ".coordinator", "skills.json"),
  ]
  const chosen = candidates.find((p) => { try { return lstatSync(p).isFile() } catch { return false } })
  if (!chosen) { if (explicit) warnings.push(`Skill manifest not found: ${candidates[0]}`); return { config: {}, path: null, warnings } }
  try {
    const raw = JSON.parse(readFileSync(chosen, "utf8")) as unknown
    if (!isRecord(raw)) return { config: {}, path: chosen, warnings: [`Malformed skill manifest (expected JSON object): ${chosen}`] }
    const pickList = (k: "enabled" | "disabled") => raw[k] === undefined ? undefined : (strList(raw[k]) ?? (warnings.push(`Ignored invalid "${k}" in ${chosen}`), undefined))
    const enabled = pickList("enabled"), disabled = pickList("disabled")
    const maxPromptBytes = raw.maxPromptBytes === undefined ? undefined : (asPosInt(raw.maxPromptBytes) ?? (warnings.push(`Ignored invalid "maxPromptBytes" in ${chosen}`), undefined))
    let roleMap: Record<string, ReadonlyArray<string>> | undefined
    if (raw.roleMap !== undefined) {
      if (isRecord(raw.roleMap)) {
        roleMap = {}
        for (const [k, v] of Object.entries(raw.roleMap)) { const rk = sOpt(k), l = strList(v); if (rk && l) roleMap[rk] = l; else warnings.push(`Ignored invalid roleMap entry "${k}" in ${chosen}`) }
      } else warnings.push(`Ignored invalid "roleMap" in ${chosen}`)
    }
    return { config: { ...(enabled !== undefined ? { enabled } : {}), ...(disabled !== undefined ? { disabled } : {}), ...(roleMap !== undefined ? { roleMap } : {}), ...(maxPromptBytes !== undefined ? { maxPromptBytes } : {}) }, path: chosen, warnings }
  } catch (err) {
    return { config: {}, path: chosen, warnings: [`Failed to load skill manifest ${chosen}: ${err instanceof Error ? err.message : String(err)}`] }
  }
}

export function discoverSkills(opts: DiscoverSkillsOptions = {}): DiscoverSkillsResult {
  const home = opts.homeDir ?? os.homedir()
  const { config: manifest, warnings } = loadSkillManifest({ manifestPath: opts.manifestPath, repoRoot: opts.repoRoot, homeDir: home })
  const roots: Array<{ dir: string; source: SkillSource }> = [
    ...(opts.repoRoot ? [{ dir: path.join(path.resolve(opts.repoRoot), ".agents", "skills"), source: "repo" as const }] : []),
    ...(opts.extraRoots ?? []).map((dir) => ({ dir: path.resolve(dir), source: "custom" as const })),
    ...(opts.includeUserGlobal !== false ? [{ dir: path.join(home, ".agents", "skills"), source: "user" as const }] : []),
  ]
  const realRepo = opts.repoRoot ? safeRealpath(opts.repoRoot) : null, realSandbox = opts.sandboxWorktree ? safeRealpath(opts.sandboxWorktree) : null
  const lockedRoots = LOCKED_HOME_SUBPATHS.map((sub) => { const p = path.resolve(home, sub); return safeRealpath(p) ?? p })
  const enabledAllow = manifest.enabled ? new Set(manifest.enabled) : null, disabledSet = new Set(manifest.disabled ?? [])
  const byName = new Map<string, SkillEntry>(), skipped: Array<SkippedSkill> = []

  for (const { dir, source } of roots) {
    let entries: Array<import("node:fs").Dirent>
    try { entries = readdirSync(dir, { withFileTypes: true }).sort((a, b) => cmpStr(a.name, b.name)) } catch { continue }
    for (const ent of entries) {
      if (!ent.isDirectory() && !ent.isSymbolicLink()) continue
      if (ent.isSymbolicLink() && !safeRealpath(path.join(dir, ent.name))) { skipped.push({ path: path.join(dir, ent.name), reason: "broken_symlink_or_unresolvable" }); continue }
      const skillPath = path.join(dir, ent.name, "SKILL.md")
      try { lstatSync(skillPath) } catch { continue }
      const realSkill = safeRealpath(skillPath)
      if (!realSkill) { skipped.push({ path: skillPath, reason: "broken_symlink_or_unresolvable" }); continue }
      let raw: string
      try { raw = readFileSync(realSkill, "utf8") } catch (err) { skipped.push({ path: skillPath, reason: `unreadable: ${err instanceof Error ? err.message : String(err)}` }); continue }
      const parsed = parseSkillFrontmatter(raw)
      if (!parsed) { skipped.push({ path: skillPath, reason: "invalid_frontmatter" }); continue }
      if (byName.has(parsed.name)) continue
      const roles = [...new Set([...(parsed.roles.length > 0 ? parsed.roles : parsed.tags), ...Object.entries(manifest.roleMap ?? {}).filter(([, ns]) => ns.includes(parsed.name)).map(([r]) => r)])]
      const inAllowedTree = (realRepo !== null && isInsideDir(realRepo, realSkill)) || (realSandbox !== null && isInsideDir(realSandbox, realSkill))
      const inLockedHost = lockedRoots.some((locked) => realSkill === locked || isInsideDir(locked, realSkill))
      const enabled = (enabledAllow === null || enabledAllow.has(parsed.name)) && !disabledSet.has(parsed.name)
      byName.set(parsed.name, { name: parsed.name, description: parsed.description, skillPath, source, roles, enabled, readableInSandbox: inAllowedTree && !inLockedHost })
    }
  }
  return { skills: [...byName.values()], skipped, manifest, warnings }
}

/**
 * Filter enabled skills by sandbox readability, explicit names, or target role/kind/taskType.
 * Role matching keeps a skill when: `names` is omitted and either `role` is unset/`"*"`, the skill
 * is listed in `roleMap[role]`, `skill.roles` is empty (unrestricted), or `skill.roles` includes `"*"` or `role`.
 */
export function filterSkillsForRole(skills: ReadonlyArray<SkillEntry>, opts: FilterSkillsOptions = {}): Array<SkillEntry> {
  const base = skills.filter((s) => s.enabled && (!opts.sandboxOnly || s.readableInSandbox))
  if (opts.names !== undefined) { const wanted = new Set(opts.names); return base.filter((s) => wanted.has(s.name)) }
  const target = (sOpt(opts.role) ?? sOpt(opts.kind) ?? sOpt(opts.taskType))?.toLowerCase()
  if (!target || target === "*") return base
  const mapped = new Set<string>(Object.entries(opts.roleMap ?? {}).filter(([k]) => k.toLowerCase() === target).flatMap(([, v]) => v))
  return base.filter((s) => mapped.has(s.name) || s.roles.length === 0 || s.roles.some((r) => r === "*" || r.toLowerCase() === target))
}

export function renderSkillsPromptBlock(opts: RenderSkillsOptions = {}): RenderSkillsResult {
  const { skills, skipped, manifest } = discoverSkills(opts)
  const matched = filterSkillsForRole(skills, { ...opts, roleMap: opts.roleMap ?? manifest.roleMap })
  if (matched.length === 0) return { text: "", included: [], omittedCount: 0, totalBytes: 0, skipped }
  const maxBytes = opts.maxBytes ?? manifest.maxPromptBytes ?? 4096, repoAbs = opts.repoRoot ? path.resolve(opts.repoRoot) : null
  const lines: Array<string> = [PROMPT_HEADER], included: Array<SkillEntry> = []
  for (let i = 0; i < matched.length; i++) {
    const s = matched[i]!, displayPath = opts.relativeToRoot && repoAbs && isInsideDir(repoAbs, s.skillPath) ? path.relative(repoAbs, s.skillPath) : s.skillPath
    const line = `- ${sanitizeText(s.name)}: ${sanitizeText(s.description)} (read: ${sanitizeText(displayPath)})`, rem = matched.length - (i + 1)
    const candidate = [...lines, line, ...(rem > 0 ? [`(+${rem} more skills omitted due to budget)`] : [])].join("\n")
    if (Buffer.byteLength(candidate, "utf8") <= maxBytes) { lines.push(line); included.push(s) } else break
  }
  const omittedCount = matched.length - included.length
  if (omittedCount > 0) {
    const withNote = [...lines, `(+${omittedCount} more skills omitted due to budget)`].join("\n")
    if (Buffer.byteLength(withNote, "utf8") > maxBytes) return { text: "", included: [], omittedCount: matched.length, totalBytes: 0, skipped }
    return { text: withNote, included, omittedCount, totalBytes: Buffer.byteLength(withNote, "utf8"), skipped }
  }
  const text = lines.join("\n")
  return { text, included, omittedCount: 0, totalBytes: Buffer.byteLength(text, "utf8"), skipped }
}
