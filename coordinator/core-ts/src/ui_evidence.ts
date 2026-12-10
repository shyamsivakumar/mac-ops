import { existsSync, readFileSync, realpathSync, statSync, writeFileSync } from "node:fs"
import path from "node:path"
import { isRecord, SHA_RE, sha256Hex } from "./util"

const HEX64_RE = /^[0-9a-f]{64}$/
const PNG_MAGIC = [0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a] as const
const u32BE = (b: Uint8Array, o: number) => ((b[o]! << 24) | (b[o + 1]! << 16) | (b[o + 2]! << 8) | b[o + 3]!) >>> 0
const u32LE = (b: Uint8Array, o: number) => (b[o]! | (b[o + 1]! << 8) | (b[o + 2]! << 16) | (b[o + 3]! << 24)) >>> 0
const ascii4 = (b: Uint8Array, o: number) => String.fromCharCode(b[o]!, b[o + 1]!, b[o + 2]!, b[o + 3]!)

export interface UiEvidenceEntryObject { readonly path: string; readonly viewport: string; readonly route: string }
export type UiEvidenceEntryInput = UiEvidenceEntryObject | readonly [string, string, string]
export interface UiEvidenceScreenshot { readonly path: string; readonly route: string; readonly viewport: string; readonly sha256: string; readonly bytes: number }
export interface UiEvidenceManifest { readonly schema_version: 1; readonly repo: string; readonly head: string; readonly captured_at: string; readonly screenshots: ReadonlyArray<UiEvidenceScreenshot> }
export interface RecordManifestOptions { readonly repo: string; readonly head: string; readonly entries: Iterable<UiEvidenceEntryInput> }
export interface VerifyManifestOptions { readonly expectedHead: string; readonly expectedRepo?: string | null; readonly minScreenshots?: number }
export interface VerifyManifestResult { readonly ok: boolean; readonly errors: ReadonlyArray<string>; readonly manifest?: UiEvidenceManifest }

const isValidPng = (buf: Uint8Array): boolean => {
  if (buf.byteLength < 33 || !PNG_MAGIC.every((b, i) => buf[i] === b)) return false
  let pos = 8, sawIhdr = false
  while (pos + 12 <= buf.byteLength) {
    const len = u32BE(buf, pos), type = ascii4(buf, pos + 4), next = pos + 12 + len
    if (next > buf.byteLength) return false
    if (pos === 8) { if (type !== "IHDR" || len !== 13 || u32BE(buf, 16) === 0 || u32BE(buf, 20) === 0) return false; sawIhdr = true }
    else if (type === "IEND") return sawIhdr && len === 0
    pos = next
  }
  return false
}

const isValidJpeg = (buf: Uint8Array): boolean => {
  if (buf.byteLength < 4 || buf[0] !== 0xff || buf[1] !== 0xd8) return false
  let pos = 2, hasSof = false
  while (pos + 1 < buf.byteLength) {
    if (buf[pos] !== 0xff) return false
    while (pos < buf.byteLength && buf[pos] === 0xff) pos += 1
    if (pos >= buf.byteLength) return false
    const marker = buf[pos++]!
    if (marker === 0x00 || marker === 0xd8 || marker === 0x01 || (marker >= 0xd0 && marker <= 0xd7)) continue
    if (marker === 0xd9) return hasSof
    if (pos + 2 > buf.byteLength) return false
    const segLen = (buf[pos]! << 8) | buf[pos + 1]!
    if (segLen < 2 || pos + segLen > buf.byteLength) return false
    if (marker >= 0xc0 && marker <= 0xc3) { if (segLen < 7 || ((buf[pos + 3]! << 8) | buf[pos + 4]!) === 0 || ((buf[pos + 5]! << 8) | buf[pos + 6]!) === 0) return false; hasSof = true }
    pos += segLen
    if (marker === 0xda) {
      while (pos + 1 < buf.byteLength) {
        if (buf[pos] === 0xff) { const n = buf[pos + 1]!; if (n === 0xd9) return hasSof; if (n === 0x00 || (n >= 0xd0 && n <= 0xd7) || n === 0xff) { pos += n === 0xff ? 1 : 2; continue } break }
        pos += 1
      }
      if (pos + 1 >= buf.byteLength) return false
    }
  }
  return false
}

const isValidWebp = (buf: Uint8Array): boolean => {
  if (buf.byteLength < 20 || ascii4(buf, 0) !== "RIFF" || ascii4(buf, 8) !== "WEBP") return false
  const riffSize = u32LE(buf, 4), fourcc = ascii4(buf, 12), chunkSize = u32LE(buf, 16)
  if (riffSize < 12 || 8 + riffSize > buf.byteLength || 20 + chunkSize > 8 + riffSize) return false
  if (fourcc === "VP8 ") return chunkSize >= 10 && buf[23] === 0x9d && buf[24] === 0x01 && buf[25] === 0x2a && ((buf[26]! | (buf[27]! << 8)) & 0x3fff) > 0 && ((buf[28]! | (buf[29]! << 8)) & 0x3fff) > 0
  if (fourcc === "VP8L") { if (chunkSize < 5 || buf[20] !== 0x2f) return false; const bits = u32LE(buf, 21); return (bits & 0x3fff) + 1 > 0 && ((bits >> 14) & 0x3fff) + 1 > 0 }
  if (fourcc === "VP8X") return chunkSize >= 10 && (buf[24]! | (buf[25]! << 8) | (buf[26]! << 16)) + 1 > 0 && (buf[27]! | (buf[28]! << 8) | (buf[29]! << 16)) + 1 > 0
  return false
}

/** Validate PNG, JPEG, or WEBP container headers, non-zero dimensions, and end markers. */
export const isValidImageBytes = (buf: Uint8Array): boolean =>
  buf instanceof Uint8Array && buf.byteLength > 0 && (isValidPng(buf) || isValidJpeg(buf) || isValidWebp(buf))

const isInsideRoot = (rootReal: string, candidate: string): boolean => {
  const rel = path.relative(rootReal, candidate)
  return Boolean(rel) && rel !== "." && rel !== ".." && !rel.startsWith(`..${path.sep}`) && !path.isAbsolute(rel)
}

const isSafeRelativePath = (rel: unknown): rel is string => {
  if (typeof rel !== "string" || !rel || rel.includes("\0") || rel.startsWith("/") || rel.startsWith("\\") || path.posix.isAbsolute(rel) || path.isAbsolute(rel) || rel.split(/[\\/]+/).some((p) => p === "..")) return false
  return path.posix.resolve("/__ui_root__", rel.split(path.sep).join("/")).startsWith("/__ui_root__/")
}

function resolveSafeTarget(rootReal: string, rel: unknown): { readonly ok: true; readonly resolvedPath: string } | { readonly ok: false; readonly reason: "escape" | "missing" } {
  if (!isSafeRelativePath(rel)) return { ok: false, reason: "escape" }
  const joined = path.resolve(rootReal, rel)
  if (!isInsideRoot(rootReal, joined)) return { ok: false, reason: "escape" }
  if (!existsSync(joined)) return { ok: false, reason: "missing" }
  let targetReal: string; try { targetReal = realpathSync(joined) } catch { return { ok: false, reason: "missing" } }
  if (!isInsideRoot(rootReal, targetReal)) return { ok: false, reason: "escape" }
  try { if (!statSync(targetReal).isFile()) return { ok: false, reason: "missing" } } catch { return { ok: false, reason: "missing" } }
  return { ok: true, resolvedPath: targetReal }
}

/** Record a SHA-256 pinned manifest.json inside uiDir after validating image headers and paths. */
export function recordManifest(uiDir: string, opts: RecordManifestOptions): UiEvidenceManifest {
  if (typeof opts.repo !== "string" || !opts.repo.trim()) throw new Error("invalid repo")
  if (typeof opts.head !== "string" || !SHA_RE.test(opts.head)) throw new Error("invalid head sha")
  if (!existsSync(uiDir)) throw new Error(`uiDir does not exist: ${uiDir}`)
  const rootReal = realpathSync(uiDir)
  if (!statSync(rootReal).isDirectory()) throw new Error(`uiDir is not a directory: ${uiDir}`)

  const screenshots: Array<UiEvidenceScreenshot> = []
  for (const entry of opts.entries) {
    let rel: unknown, viewport: unknown, route: unknown
    if (Array.isArray(entry)) { if (entry.length !== 3) throw new Error("entry must be [path, viewport, route] or object"); [rel, viewport, route] = entry }
    else if (isRecord(entry)) { ({ path: rel, viewport, route } = entry) }
    else throw new Error("entry must be [path, viewport, route] or object")
    if (typeof rel !== "string" || !rel || typeof viewport !== "string" || !viewport || typeof route !== "string" || !route) throw new Error("entry path, viewport, and route must be non-empty strings")
    const target = resolveSafeTarget(rootReal, rel)
    if (!target.ok) throw new Error(target.reason === "escape" ? `path escapes ui_dir: ${rel}` : `missing screenshot: ${rel}`)
    const raw = readFileSync(target.resolvedPath)
    if (!isValidImageBytes(raw)) throw new Error(`invalid image header: ${rel}`)
    screenshots.push({ path: rel.split(path.sep).join("/").replace(/^\.\//, ""), route, viewport, sha256: sha256Hex(raw), bytes: raw.byteLength })
  }
  if (screenshots.length === 0) throw new Error("at least one screenshot is required")

  const manifest: UiEvidenceManifest = { schema_version: 1, repo: opts.repo, head: opts.head, captured_at: new Date().toISOString().replace(/\.\d{3}Z$/, "Z"), screenshots }
  writeFileSync(path.join(rootReal, "manifest.json"), `${JSON.stringify(manifest, null, 2)}\n`, "utf8")
  return manifest
}

type ReadImageBytesFn = (rel: string) => { readonly ok: true; readonly bytes: Uint8Array } | { readonly ok: false; readonly error: string }

function validateManifestCore(data: unknown, opts: VerifyManifestOptions, readImageBytes: ReadImageBytesFn): VerifyManifestResult {
  if (typeof opts.expectedHead !== "string" || !SHA_RE.test(opts.expectedHead)) return { ok: false, errors: ["invalid expected_head"] }
  const minScreenshots = opts.minScreenshots ?? 1
  if (!Number.isInteger(minScreenshots) || minScreenshots < 1) return { ok: false, errors: ["min_screenshots must be >= 1"] }
  if (!isRecord(data) || data.schema_version !== 1) return { ok: false, errors: ["malformed manifest schema"] }
  const errors: Array<string> = []
  if (data.head !== opts.expectedHead) errors.push(`head mismatch: expected ${opts.expectedHead}, got ${JSON.stringify(data.head)}`)
  if (opts.expectedRepo != null && data.repo !== opts.expectedRepo) errors.push(`repo mismatch: expected ${JSON.stringify(opts.expectedRepo)}, got ${JSON.stringify(data.repo)}`)
  if (!Array.isArray(data.screenshots)) return { ok: false, errors: [...errors, "malformed screenshots list"] }
  if (data.screenshots.length < minScreenshots) errors.push(`too few screenshots: ${data.screenshots.length} < ${minScreenshots}`)

  data.screenshots.forEach((item, idx) => {
    if (!isRecord(item)) { errors.push(`screenshot[${idx}] malformed`); return }
    const { path: rel, route, viewport, sha256: digest, bytes: nbytes } = item
    if (typeof rel !== "string" || !rel || typeof route !== "string" || !route || typeof viewport !== "string" || !viewport || typeof digest !== "string" || !HEX64_RE.test(digest) || typeof nbytes !== "number" || !Number.isInteger(nbytes) || nbytes < 1) { errors.push(`screenshot[${idx}] malformed`); return }
    if (!isSafeRelativePath(rel)) { errors.push(`path escapes ui_dir: ${rel}`); return }
    const img = readImageBytes(rel); if (!img.ok) { errors.push(img.error); return }
    if (!isValidImageBytes(img.bytes)) { errors.push(`invalid image header: ${rel}`); return }
    if (img.bytes.byteLength !== nbytes) errors.push(`byte size mismatch: ${rel}`)
    if (sha256Hex(img.bytes) !== digest) errors.push(`sha256 mismatch: ${rel}`)
  })
  return errors.length > 0 ? { ok: false, errors } : { ok: true, errors: [], manifest: data as unknown as UiEvidenceManifest }
}

/** Verify an in-memory UI screenshot manifest against expected head, optional repo, byte sizes, and SHA-256 digests. */
export const verifyManifestObject = (manifest: unknown, files: Readonly<Record<string, string | Uint8Array>>, opts: VerifyManifestOptions): VerifyManifestResult =>
  validateManifestCore(manifest, opts, (rel) => {
    const raw = Object.hasOwn(files, rel) ? files[rel] : undefined
    return typeof raw !== "string" && !(raw instanceof Uint8Array) ? { ok: false, error: `missing screenshot: ${rel}` } : { ok: true, bytes: typeof raw === "string" ? Buffer.from(raw, "base64") : raw }
  })

/** Verify a UI screenshot manifest against expected head, optional repo, byte sizes, and SHA-256 digests. */
export function verifyManifest(uiDir: string, opts: VerifyManifestOptions): VerifyManifestResult {
  if (typeof opts.expectedHead !== "string" || !SHA_RE.test(opts.expectedHead)) return { ok: false, errors: ["invalid expected_head"] }
  const minScreenshots = opts.minScreenshots ?? 1
  if (!Number.isInteger(minScreenshots) || minScreenshots < 1) return { ok: false, errors: ["min_screenshots must be >= 1"] }
  if (!existsSync(uiDir)) return { ok: false, errors: ["missing manifest.json"] }
  let rootReal: string; try { rootReal = realpathSync(uiDir); if (!statSync(rootReal).isDirectory()) return { ok: false, errors: ["missing manifest.json"] } } catch { return { ok: false, errors: ["missing manifest.json"] } }
  const manifestJoined = path.join(rootReal, "manifest.json"); if (!existsSync(manifestJoined)) return { ok: false, errors: ["missing manifest.json"] }
  let manifestReal: string; try { manifestReal = realpathSync(manifestJoined); if (!isInsideRoot(rootReal, manifestReal) || !statSync(manifestReal).isFile()) return { ok: false, errors: ["missing manifest.json"] } } catch { return { ok: false, errors: ["missing manifest.json"] } }
  let data: unknown; try { data = JSON.parse(readFileSync(manifestReal, "utf8")) } catch { return { ok: false, errors: ["malformed manifest.json"] } }
  return validateManifestCore(data, opts, (rel) => {
    const t = resolveSafeTarget(rootReal, rel)
    if (!t.ok) return { ok: false, error: t.reason === "escape" ? `path escapes ui_dir: ${rel}` : `missing screenshot: ${rel}` }
    try { return { ok: true, bytes: readFileSync(t.resolvedPath) } } catch { return { ok: false, error: `unreadable screenshot: ${rel}` } }
  })
}
