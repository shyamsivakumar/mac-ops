import { createHash } from "node:crypto"
import { existsSync, readFileSync, realpathSync, statSync, writeFileSync } from "node:fs"
import path from "node:path"
import { isRecord, SHA_RE } from "./util"

const HEX64_RE = /^[0-9a-f]{64}$/
const PNG_MAGIC = [0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a] as const
const JPEG_MAGIC = [0xff, 0xd8, 0xff] as const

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

/** Validate PNG, JPEG, or WEBP magic headers from raw image bytes. */
export function isValidImageBytes(buf: Uint8Array): boolean {
  if (!(buf instanceof Uint8Array) || buf.byteLength === 0) return false
  if (buf.byteLength >= PNG_MAGIC.length && PNG_MAGIC.every((b, idx) => buf[idx] === b)) return true
  if (buf.byteLength >= JPEG_MAGIC.length && JPEG_MAGIC.every((b, idx) => buf[idx] === b)) return true
  if (buf.byteLength >= 12) {
    const riff = buf[0] === 0x52 && buf[1] === 0x49 && buf[2] === 0x46 && buf[3] === 0x46
    const webp = buf[8] === 0x57 && buf[9] === 0x45 && buf[10] === 0x42 && buf[11] === 0x50
    if (riff && webp) return true
  }
  return false
}

const isInsideRoot = (rootReal: string, candidate: string): boolean => {
  const rel = path.relative(rootReal, candidate)
  return Boolean(rel) && rel !== "." && rel !== ".." && !rel.startsWith(`..${path.sep}`) && !path.isAbsolute(rel)
}

type SafeTargetResult =
  | { readonly ok: true; readonly resolvedPath: string }
  | { readonly ok: false; readonly reason: "escape" | "missing" }

function resolveSafeTarget(rootReal: string, rel: unknown): SafeTargetResult {
  if (typeof rel !== "string" || !rel || rel.includes("\0") || rel.startsWith("/") || rel.startsWith("\\")) {
    return { ok: false, reason: "escape" }
  }
  if (path.posix.isAbsolute(rel) || path.isAbsolute(rel)) return { ok: false, reason: "escape" }
  const parts = rel.split(/[\\/]+/)
  if (parts.some((p) => p === "..")) return { ok: false, reason: "escape" }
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
    const target = resolveSafeTarget(rootReal, rel)
    if (!target.ok) {
      errors.push(target.reason === "escape" ? `path escapes ui_dir: ${rel}` : `missing screenshot: ${rel}`)
      return
    }
    let raw: Buffer
    try {
      raw = readFileSync(target.resolvedPath)
    } catch {
      errors.push(`unreadable screenshot: ${rel}`)
      return
    }
    if (!isValidImageBytes(raw)) {
      errors.push(`invalid image header: ${rel}`)
      return
    }
    if (raw.byteLength !== nbytes) errors.push(`byte size mismatch: ${rel}`)
    if (sha256Hex(raw) !== digest) errors.push(`sha256 mismatch: ${rel}`)
  })

  if (errors.length > 0) return { ok: false, errors }
  return { ok: true, errors: [], manifest: data as unknown as UiEvidenceManifest }
}
