import { createHash } from "node:crypto"
import { existsSync, readFileSync, realpathSync, statSync, writeFileSync } from "node:fs"
import path from "node:path"
import { isRecord, SHA_RE } from "./util"

const HEX64_RE = /^[0-9a-f]{64}$/
const PNG_MAGIC = [0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a] as const

const readU32BE = (buf: Uint8Array, off: number): number =>
  ((buf[off]! << 24) | (buf[off + 1]! << 16) | (buf[off + 2]! << 8) | buf[off + 3]!) >>> 0

const readU32LE = (buf: Uint8Array, off: number): number =>
  (buf[off]! | (buf[off + 1]! << 8) | (buf[off + 2]! << 16) | (buf[off + 3]! << 24)) >>> 0

const ascii4 = (buf: Uint8Array, off: number): string =>
  String.fromCharCode(buf[off]!, buf[off + 1]!, buf[off + 2]!, buf[off + 3]!)

export interface UiEvidenceEntryObject {
  readonly path: string
  readonly viewport: string
  readonly route: string
}

export type UiEvidenceEntryInput = UiEvidenceEntryObject | readonly [string, string, string]

export interface UiEvidenceScreenshot {
  readonly path: string
  readonly route: string
  readonly viewport: string
  readonly sha256: string
  readonly bytes: number
}

export interface UiEvidenceManifest {
  readonly schema_version: 1
  readonly repo: string
  readonly head: string
  readonly captured_at: string
  readonly screenshots: ReadonlyArray<UiEvidenceScreenshot>
}

export interface RecordManifestOptions {
  readonly repo: string
  readonly head: string
  readonly entries: Iterable<UiEvidenceEntryInput>
}

export interface VerifyManifestOptions {
  readonly expectedHead: string
  readonly expectedRepo?: string | null
  readonly minScreenshots?: number
}

export interface VerifyManifestResult {
  readonly ok: boolean
  readonly errors: ReadonlyArray<string>
  readonly manifest?: UiEvidenceManifest
}

const isValidPng = (buf: Uint8Array): boolean => {
  if (buf.byteLength < 33 || !PNG_MAGIC.every((b, idx) => buf[idx] === b)) return false
  let pos = 8
  let sawIhdr = false
  while (pos + 12 <= buf.byteLength) {
    const len = readU32BE(buf, pos)
    const type = ascii4(buf, pos + 4)
    const next = pos + 12 + len
    if (next > buf.byteLength) return false
    if (pos === 8) {
      if (type !== "IHDR" || len !== 13) return false
      const width = readU32BE(buf, 16)
      const height = readU32BE(buf, 20)
      if (width === 0 || height === 0) return false
      sawIhdr = true
    } else if (type === "IEND") {
      return sawIhdr && len === 0
    }
    pos = next
  }
  return false
}

const isValidJpeg = (buf: Uint8Array): boolean => {
  if (buf.byteLength < 4 || buf[0] !== 0xff || buf[1] !== 0xd8) return false
  let pos = 2
  let hasSof = false
  while (pos + 1 < buf.byteLength) {
    if (buf[pos] !== 0xff) return false
    while (pos < buf.byteLength && buf[pos] === 0xff) pos += 1
    if (pos >= buf.byteLength) return false
    const marker = buf[pos++]!
    if (marker === 0x00) continue
    if (marker === 0xd9) return hasSof
    if (marker === 0xd8 || (marker >= 0xd0 && marker <= 0xd7) || marker === 0x01) continue
    if (pos + 2 > buf.byteLength) return false
    const segLen = (buf[pos]! << 8) | buf[pos + 1]!
    if (segLen < 2 || pos + segLen > buf.byteLength) return false
    if (marker >= 0xc0 && marker <= 0xc3) {
      if (segLen < 7) return false
      const height = (buf[pos + 3]! << 8) | buf[pos + 4]!
      const width = (buf[pos + 5]! << 8) | buf[pos + 6]!
      if (height === 0 || width === 0) return false
      hasSof = true
    }
    pos += segLen
    if (marker === 0xda) {
      while (pos + 1 < buf.byteLength) {
        if (buf[pos] === 0xff) {
          const next = buf[pos + 1]!
          if (next === 0xd9) return hasSof
          if (next === 0x00 || (next >= 0xd0 && next <= 0xd7) || next === 0xff) {
            pos += next === 0xff ? 1 : 2
            continue
          }
          break
        }
        pos += 1
      }
      if (pos + 1 >= buf.byteLength) return false
    }
  }
  return false
}

const isValidWebp = (buf: Uint8Array): boolean => {
  if (buf.byteLength < 20) return false
  if (ascii4(buf, 0) !== "RIFF" || ascii4(buf, 8) !== "WEBP") return false
  const riffSize = readU32LE(buf, 4)
  if (riffSize < 12 || 8 + riffSize > buf.byteLength) return false
  const fourcc = ascii4(buf, 12)
  const chunkSize = readU32LE(buf, 16)
  if (20 + chunkSize > 8 + riffSize) return false
  if (fourcc === "VP8 ") {
    if (chunkSize < 10) return false
    if (buf[23] !== 0x9d || buf[24] !== 0x01 || buf[25] !== 0x2a) return false
    const width = (buf[26]! | (buf[27]! << 8)) & 0x3fff
    const height = (buf[28]! | (buf[29]! << 8)) & 0x3fff
    return width > 0 && height > 0
  }
  if (fourcc === "VP8L") {
    if (chunkSize < 5 || buf[20] !== 0x2f) return false
    const bits = readU32LE(buf, 21)
    const width = (bits & 0x3fff) + 1
    const height = ((bits >> 14) & 0x3fff) + 1
    return width > 0 && height > 0
  }
  if (fourcc === "VP8X") {
    if (chunkSize < 10) return false
    const width = (buf[24]! | (buf[25]! << 8) | (buf[26]! << 16)) + 1
    const height = (buf[27]! | (buf[28]! << 8) | (buf[29]! << 16)) + 1
    return width > 0 && height > 0
  }
  return false
}

/** Validate PNG, JPEG, or WEBP container headers, non-zero dimensions, and end markers. */
export function isValidImageBytes(buf: Uint8Array): boolean {
  if (!(buf instanceof Uint8Array) || buf.byteLength === 0) return false
  return isValidPng(buf) || isValidJpeg(buf) || isValidWebp(buf)
}

const isInsideRoot = (rootReal: string, candidate: string): boolean => {
  const rel = path.relative(rootReal, candidate)
  return Boolean(rel) && rel !== "." && rel !== ".." && !rel.startsWith(`..${path.sep}`) && !path.isAbsolute(rel)
}

type SafeTargetResult =
  | { readonly ok: true; readonly resolvedPath: string }
  | { readonly ok: false; readonly reason: "escape" | "missing" }

const isSafeRelativePath = (rel: unknown): rel is string => {
  if (typeof rel !== "string" || !rel || rel.includes("\0") || rel.startsWith("/") || rel.startsWith("\\")) {
    return false
  }
  if (path.posix.isAbsolute(rel) || path.isAbsolute(rel)) return false
  const parts = rel.split(/[\\/]+/)
  if (parts.some((p) => p === "..")) return false
  const syntheticRoot = "/__ui_root__"
  const joined = path.posix.resolve(syntheticRoot, rel.split(path.sep).join("/"))
  return joined.startsWith(`${syntheticRoot}/`)
}

function resolveSafeTarget(rootReal: string, rel: unknown): SafeTargetResult {
  if (!isSafeRelativePath(rel)) return { ok: false, reason: "escape" }
  const joined = path.resolve(rootReal, rel)
  if (!isInsideRoot(rootReal, joined)) return { ok: false, reason: "escape" }
  if (!existsSync(joined)) return { ok: false, reason: "missing" }
  let targetReal: string
  try {
    targetReal = realpathSync(joined)
  } catch {
    return { ok: false, reason: "missing" }
  }
  if (!isInsideRoot(rootReal, targetReal)) return { ok: false, reason: "escape" }
  try {
    if (!statSync(targetReal).isFile()) return { ok: false, reason: "missing" }
  } catch {
    return { ok: false, reason: "missing" }
  }
  return { ok: true, resolvedPath: targetReal }
}

const unpackEntry = (entry: UiEvidenceEntryInput): readonly [string, string, string] => {
  let rel: unknown
  let viewport: unknown
  let route: unknown
  if (Array.isArray(entry)) {
    if (entry.length !== 3) throw new Error("entry must be [path, viewport, route] or object")
    ;[rel, viewport, route] = entry
  } else if (isRecord(entry)) {
    rel = entry.path
    viewport = entry.viewport
    route = entry.route
  } else {
    throw new Error("entry must be [path, viewport, route] or object")
  }
  if (typeof rel !== "string" || !rel || typeof viewport !== "string" || !viewport || typeof route !== "string" || !route) {
    throw new Error("entry path, viewport, and route must be non-empty strings")
  }
  return [rel, viewport, route]
}

const sha256Hex = (buf: Uint8Array): string => createHash("sha256").update(buf).digest("hex")

/** Record a SHA-256 pinned manifest.json inside uiDir after validating image headers and paths. */
export function recordManifest(uiDir: string, opts: RecordManifestOptions): UiEvidenceManifest {
  if (typeof opts.repo !== "string" || !opts.repo.trim()) throw new Error("invalid repo")
  if (typeof opts.head !== "string" || !SHA_RE.test(opts.head)) throw new Error("invalid head sha")
  if (!existsSync(uiDir)) throw new Error(`uiDir does not exist: ${uiDir}`)
  const rootReal = realpathSync(uiDir)
  if (!statSync(rootReal).isDirectory()) throw new Error(`uiDir is not a directory: ${uiDir}`)

  const screenshots: Array<UiEvidenceScreenshot> = []
  for (const entry of opts.entries) {
    const [rel, viewport, route] = unpackEntry(entry)
    const target = resolveSafeTarget(rootReal, rel)
    if (!target.ok) {
      throw new Error(target.reason === "escape" ? `path escapes ui_dir: ${rel}` : `missing screenshot: ${rel}`)
    }
    const raw = readFileSync(target.resolvedPath)
    if (!isValidImageBytes(raw)) throw new Error(`invalid image header: ${rel}`)
    screenshots.push({
      path: rel.split(path.sep).join("/").replace(/^\.\//, ""),
      route,
      viewport,
      sha256: sha256Hex(raw),
      bytes: raw.byteLength,
    })
  }
  if (screenshots.length === 0) throw new Error("at least one screenshot is required")

  const manifest: UiEvidenceManifest = {
    schema_version: 1,
    repo: opts.repo,
    head: opts.head,
    captured_at: new Date().toISOString().replace(/\.\d{3}Z$/, "Z"),
    screenshots,
  }
  writeFileSync(path.join(rootReal, "manifest.json"), `${JSON.stringify(manifest, null, 2)}\n`, "utf8")
  return manifest
}

type ReadImageBytesFn = (
  rel: string
) => { readonly ok: true; readonly bytes: Uint8Array } | { readonly ok: false; readonly error: string }

function validateManifestCore(
  data: unknown,
  opts: VerifyManifestOptions,
  readImageBytes: ReadImageBytesFn
): VerifyManifestResult {
  if (typeof opts.expectedHead !== "string" || !SHA_RE.test(opts.expectedHead)) {
    return { ok: false, errors: ["invalid expected_head"] }
  }
  const minScreenshots = opts.minScreenshots ?? 1
  if (!Number.isInteger(minScreenshots) || minScreenshots < 1) {
    return { ok: false, errors: ["min_screenshots must be >= 1"] }
  }
  if (!isRecord(data) || data.schema_version !== 1) {
    return { ok: false, errors: ["malformed manifest schema"] }
  }

  const errors: Array<string> = []
  if (data.head !== opts.expectedHead) {
    errors.push(`head mismatch: expected ${opts.expectedHead}, got ${JSON.stringify(data.head)}`)
  }
  if (opts.expectedRepo !== undefined && opts.expectedRepo !== null && data.repo !== opts.expectedRepo) {
    errors.push(`repo mismatch: expected ${JSON.stringify(opts.expectedRepo)}, got ${JSON.stringify(data.repo)}`)
  }
  if (!Array.isArray(data.screenshots)) {
    return { ok: false, errors: [...errors, "malformed screenshots list"] }
  }
  if (data.screenshots.length < minScreenshots) {
    errors.push(`too few screenshots: ${data.screenshots.length} < ${minScreenshots}`)
  }

  data.screenshots.forEach((item, idx) => {
    if (!isRecord(item)) {
      errors.push(`screenshot[${idx}] malformed`)
      return
    }
    const { path: rel, route, viewport, sha256: digest, bytes: nbytes } = item
    if (
      typeof rel !== "string" || !rel ||
      typeof route !== "string" || !route ||
      typeof viewport !== "string" || !viewport ||
      typeof digest !== "string" || !HEX64_RE.test(digest) ||
      typeof nbytes !== "number" || !Number.isInteger(nbytes) || nbytes < 1
    ) {
      errors.push(`screenshot[${idx}] malformed`)
      return
    }
    if (!isSafeRelativePath(rel)) {
      errors.push(`path escapes ui_dir: ${rel}`)
      return
    }
    const img = readImageBytes(rel)
    if (!img.ok) {
      errors.push(img.error)
      return
    }
    if (!isValidImageBytes(img.bytes)) {
      errors.push(`invalid image header: ${rel}`)
      return
    }
    if (img.bytes.byteLength !== nbytes) errors.push(`byte size mismatch: ${rel}`)
    if (sha256Hex(img.bytes) !== digest) errors.push(`sha256 mismatch: ${rel}`)
  })

  if (errors.length > 0) return { ok: false, errors }
  return { ok: true, errors: [], manifest: data as unknown as UiEvidenceManifest }
}

/** Verify an in-memory UI screenshot manifest against expected head, optional repo, byte sizes, and SHA-256 digests. */
export function verifyManifestObject(
  manifest: unknown,
  files: Readonly<Record<string, string | Uint8Array>>,
  opts: VerifyManifestOptions
): VerifyManifestResult {
  return validateManifestCore(manifest, opts, (rel) => {
    const rawVal = Object.hasOwn(files, rel) ? files[rel] : undefined
    if (typeof rawVal !== "string" && !(rawVal instanceof Uint8Array)) {
      return { ok: false, error: `missing screenshot: ${rel}` }
    }
    const bytes = typeof rawVal === "string" ? Buffer.from(rawVal, "base64") : rawVal
    return { ok: true, bytes }
  })
}

/** Verify a UI screenshot manifest against expected head, optional repo, byte sizes, and SHA-256 digests. */
export function verifyManifest(uiDir: string, opts: VerifyManifestOptions): VerifyManifestResult {
  if (typeof opts.expectedHead !== "string" || !SHA_RE.test(opts.expectedHead)) {
    return { ok: false, errors: ["invalid expected_head"] }
  }
  const minScreenshots = opts.minScreenshots ?? 1
  if (!Number.isInteger(minScreenshots) || minScreenshots < 1) {
    return { ok: false, errors: ["min_screenshots must be >= 1"] }
  }
  if (!existsSync(uiDir)) return { ok: false, errors: ["missing manifest.json"] }
  let rootReal: string
  try {
    rootReal = realpathSync(uiDir)
    if (!statSync(rootReal).isDirectory()) return { ok: false, errors: ["missing manifest.json"] }
  } catch {
    return { ok: false, errors: ["missing manifest.json"] }
  }

  const manifestJoined = path.join(rootReal, "manifest.json")
  if (!existsSync(manifestJoined)) return { ok: false, errors: ["missing manifest.json"] }
  let manifestReal: string
  try {
    manifestReal = realpathSync(manifestJoined)
    if (!isInsideRoot(rootReal, manifestReal) || !statSync(manifestReal).isFile()) {
      return { ok: false, errors: ["missing manifest.json"] }
    }
  } catch {
    return { ok: false, errors: ["missing manifest.json"] }
  }

  let data: unknown
  try {
    data = JSON.parse(readFileSync(manifestReal, "utf8"))
  } catch {
    return { ok: false, errors: ["malformed manifest.json"] }
  }

  return validateManifestCore(data, opts, (rel) => {
    const target = resolveSafeTarget(rootReal, rel)
    if (!target.ok) {
      return {
        ok: false,
        error: target.reason === "escape" ? `path escapes ui_dir: ${rel}` : `missing screenshot: ${rel}`,
      }
    }
    try {
      return { ok: true, bytes: readFileSync(target.resolvedPath) }
    } catch {
      return { ok: false, error: `unreadable screenshot: ${rel}` }
    }
  })
}
