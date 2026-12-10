import { existsSync } from "node:fs"
import os from "node:os"
import path from "node:path"
import { EVENT_KINDS, JOURNAL_SCHEMA_VERSION } from "./events.generated"

export type UnknownRecord = Record<string, unknown>
export const KNOWN_EVENTS: ReadonlySet<string> = new Set(EVENT_KINDS)
export const REPO_RE = /^[A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+$/
export const HEAD_RE = /^[0-9a-fA-F]{7,40}$/
export const SHA_RE = /^[0-9a-f]{40}$/
export const HEX_SHA_RE = /^[0-9a-f]{7,40}$/

const VENDORS: ReadonlyArray<readonly [string, string]> = [
  ["claude", "anthropic"], ["gpt", "openai"], ["o3", "openai"], ["o4", "openai"],
  ["kimi", "moonshot"], ["gemini", "google"], ["grok", "xai"], ["deepseek", "deepseek"],
  ["glm", "zai"], ["qwen", "qwen"], ["minimax", "minimax"], ["cursor", "cursor"]
]

export const isRecord = (v: unknown): v is UnknownRecord => typeof v === "object" && v !== null && !Array.isArray(v)
export const asNonEmptyString = (v: unknown): string | null => (typeof v === "string" && v.length > 0 ? v : null)
export const sOpt = (v: unknown): string | null => (typeof v === "string" && v.trim() ? v.trim() : null)
export const asPosInt = (v: unknown): number | null => (typeof v === "number" && Number.isInteger(v) && v > 0 ? v : null)
export const asInt = (v: unknown, lo = 1): number | null => (typeof v === "number" && Number.isInteger(v) && v >= lo ? v : null)
export const asFinite = (v: unknown): number | null => (typeof v === "number" && Number.isFinite(v) ? v : null)
export const cmpStr = (a: string, b: string): number => (a < b ? -1 : a > b ? 1 : 0)
export const round1 = (n: number): number => Math.round(n * 10) / 10
export const round3 = (n: number): number => Math.round(n * 1000) / 1000
export const isSeq = (v: unknown): v is Iterable<unknown> =>
  typeof v === "object" && v !== null && Symbol.iterator in v && !(v instanceof Uint8Array) && !isRecord(v)

export const splitLines = (s: string): Array<string> => {
  if (!s) return []
  const t = s.endsWith("\r\n") ? s.slice(0, -2) : s.endsWith("\n") || s.endsWith("\r") ? s.slice(0, -1) : s
  return t.split(/\r\n|\n|\r/)
}

export function vendorOf(model: unknown): string | null {
  const s = asNonEmptyString(model)
  if (!s) return null
  const low = s.trim().toLowerCase()
  if (!low) return null
  if (low.startsWith("cursor:") || low.startsWith("cursor/")) return "cursor"
  const name = (low.split("/").pop() ?? "").split(":")[0] ?? ""
  for (const [prefix, vendor] of VENDORS) if (name.startsWith(prefix)) return vendor
  return null
}

export const partition1 = (s: string, sep: string): readonly [string, string, string] => {
  const i = s.indexOf(sep)
  return i === -1 ? [s, "", ""] : [s.slice(0, i), sep, s.slice(i + sep.length)]
}

export const rsplit1 = (s: string, sep: string): readonly [string, string] | readonly [string] => {
  const i = s.lastIndexOf(sep)
  return i === -1 ? [s] : [s.slice(0, i), s.slice(i + sep.length)]
}

export const lastPart = (s: string, sep: string): string => {
  const i = s.lastIndexOf(sep)
  return i === -1 ? s : s.slice(i + sep.length)
}

export function posixNormpath(p: string): string {
  if (!p) return "."
  const init = p.startsWith("/") ? (p.startsWith("//") && !p.startsWith("///") ? 2 : 1) : 0
  const out: Array<string> = []
  for (const c of p.split("/")) {
    if (!c || c === ".") continue
    if (c !== ".." || (init === 0 && out.length === 0) || (out.length > 0 && out[out.length - 1] === "..")) out.push(c)
    else if (out.length > 0) out.pop()
  }
  return ((init > 0 ? "/".repeat(init) : "") + out.join("/")) || "."
}

export const parseIsoTs = (val: unknown): number | null => {
  if (typeof val === "number" && Number.isFinite(val)) return val
  if (typeof val !== "string" || !val.trim()) return null
  const ms = Date.parse(val.trim())
  return Number.isFinite(ms) ? ms / 1000 : null
}

export const hasOwn = (o: object, k: string): boolean => Object.prototype.hasOwnProperty.call(o, k)
export const firstStr = (objs: ReadonlyArray<UnknownRecord | null | undefined>, keys: ReadonlyArray<string>): string | null => {
  for (const o of objs) {
    if (!o) continue
    for (const k of keys) { const s = sOpt(o[k]); if (s !== null) return s }
  }
  return null
}
export const firstFinite = (objs: ReadonlyArray<UnknownRecord | null | undefined>, keys: ReadonlyArray<string>): number | null => {
  for (const o of objs) {
    if (!o) continue
    for (const k of keys) { const n = asFinite(o[k]); if (n !== null) return n }
  }
  return null
}
export const firstInt = (objs: ReadonlyArray<UnknownRecord | null | undefined>, keys: ReadonlyArray<string>, lo = 0): number | null => {
  for (const o of objs) {
    if (!o) continue
    for (const k of keys) { const n = asInt(o[k], lo); if (n !== null) return n }
  }
  return null
}
export const iterEvents = (stream: unknown): Iterable<unknown> =>
  isRecord(stream) ? (isSeq(stream.events) ? stream.events : isSeq(stream.rows) ? stream.rows : []) : isSeq(stream) ? stream : []

export const normRow = (row: UnknownRecord, now: number, actor = "tick"): UnknownRecord => {
  const out: UnknownRecord = { ...row }
  if (out.v === undefined) out.v = JOURNAL_SCHEMA_VERSION
  if (asFinite(out.ts) === null) out.ts = now
  if (typeof out.actor !== "string" || !out.actor) out.actor = actor
  for (const f of ["repo", "ticket", "pr", "head", "thread", "item", "attempt", "kind", "model", "arm", "job"]) {
    if (!(f in out)) out[f] = null
  }
  out.data = isRecord(out.data) ? { ...out.data } : {}
  return out
}

const hasTicketsConfig = (root: string): boolean =>
  existsSync(path.join(root, "coordinator", "config", "tickets.json"))

/** Locate the mac-ops repository root, safe inside compiled Bun binaries (`/$bunfs`). */
export function resolveRepoRoot(): string {
  const envRoot = sOpt(process.env.MAC_OPS_ROOT)
  if (envRoot) {
    const resolvedEnv = envRoot === "~" ? os.homedir() : envRoot.startsWith("~/") ? path.join(os.homedir(), envRoot.slice(2)) : path.resolve(envRoot)
    if (hasTicketsConfig(resolvedEnv)) return resolvedEnv
  }
  let cur = path.resolve(process.cwd())
  while (true) {
    if (hasTicketsConfig(cur)) return cur
    const parent = path.dirname(cur)
    if (parent === cur) break
    cur = parent
  }
  const metaDir = typeof import.meta.dir === "string" ? import.meta.dir : ""
  if (metaDir && !metaDir.startsWith("/$bunfs")) {
    const candidate = path.resolve(metaDir, "..", "..", "..")
    if (hasTicketsConfig(candidate)) return candidate
  }
  const fallback = path.join(os.homedir(), "Code", "mac-ops")
  if (existsSync(fallback)) return fallback
  return process.cwd()
}
