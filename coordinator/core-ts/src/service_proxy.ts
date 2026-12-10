import { createHash } from "node:crypto"
import { closeSync, existsSync, fsyncSync, mkdirSync, openSync, readFileSync, renameSync, statSync, unlinkSync, writeFileSync } from "node:fs"
import net from "node:net"
import os from "node:os"
import path from "node:path"
import { asInt, asPosInt, cmpStr, isRecord, sOpt } from "./util"

const CONTROL_CHAR_RE = /[\x00-\x1f\x7f]/
const DEFAULT_PROXY_PORT = 14789
const HOP_BY_HOP: ReadonlySet<string> = new Set([
  "connection", "keep-alive", "transfer-encoding", "proxy-authenticate", "proxy-authorization", "te", "trailers", "upgrade",
])
const validPort = (v: unknown, lo = 1): number | null => { const n = asInt(v, lo); return n !== null && n <= 65535 ? n : null }

export interface ServiceRecord {
  readonly host: string; readonly script: string; readonly project: string; readonly branch: string | null
  readonly worktree: string; readonly port: number; readonly pid: number; readonly healthPath?: string
  readonly registeredAt: number; readonly url: string
}
export interface RegisterServiceResult {
  readonly record: ServiceRecord
  readonly env: { readonly PORT: string; readonly COORD_SERVICE_HOST: string; readonly COORD_SERVICE_URL: string }
}
export interface ServiceProxyHandle { readonly port: number; readonly host: string; readonly stop: () => Promise<void> }

const resolveStateDir = (stateDir?: string): string => {
  const raw = sOpt(stateDir)
  if (!raw) return path.join(os.homedir(), ".local", "state", "coordinator")
  return raw === "~" ? os.homedir() : raw.startsWith("~/") ? path.join(os.homedir(), raw.slice(2)) : path.resolve(raw)
}
const registryFile = (stateDir?: string): string => path.join(resolveStateDir(stateDir), "services.json")
const sanitizeSeg = (raw: string): string => raw.toLowerCase().replace(/[^a-z0-9-]+/g, "-").replace(/^-+|-+$/g, "")
const extractHost = (raw: string | null): string => (sOpt(raw)?.toLowerCase() ?? "").replace(/:\d+$/, "")

function assertCleanText(val: unknown, field: string): string {
  if (typeof val !== "string" || CONTROL_CHAR_RE.test(val)) throw new Error(`Invalid ${field}`)
  const trimmed = val.trim()
  if (!trimmed) throw new Error(`Empty ${field}`)
  return trimmed
}

/** Build a deterministic RFC-1123 `.localhost` service hostname capped at 63 chars on the leftmost label. */
export function buildServiceHost(opts: { readonly script: string; readonly branch?: string | null; readonly project: string }): string {
  const scriptSeg = sanitizeSeg(assertCleanText(opts.script, "script")), projectSeg = sanitizeSeg(assertCleanText(opts.project, "project"))
  if (!scriptSeg || !projectSeg) throw new Error("script and project must contain alphanumeric characters")
  let branchSeg = ""
  if (opts.branch !== undefined && opts.branch !== null) {
    if (typeof opts.branch !== "string" || CONTROL_CHAR_RE.test(opts.branch)) throw new Error("Invalid branch")
    const trimmed = opts.branch.trim(), low = trimmed.toLowerCase()
    if (trimmed && low !== "main" && low !== "master") branchSeg = sanitizeSeg(trimmed)
  }
  const raw = branchSeg ? `${scriptSeg}--${branchSeg}--${projectSeg}` : `${scriptSeg}--${projectSeg}`
  const label = raw.length <= 63 ? raw : `${raw.slice(0, 54)}-${createHash("sha256").update(raw).digest("hex").slice(0, 8)}`
  return `${label}.localhost`
}

function parseServiceRecord(raw: unknown): ServiceRecord | null {
  if (!isRecord(raw)) return null
  const host = sOpt(raw.host)?.toLowerCase(), script = sOpt(raw.script), project = sOpt(raw.project)
  const worktree = sOpt(raw.worktree), url = sOpt(raw.url), port = asPosInt(raw.port), pid = asPosInt(raw.pid)
  const registeredAt = typeof raw.registeredAt === "number" && Number.isFinite(raw.registeredAt) ? raw.registeredAt : null
  if (!host || !script || !project || !worktree || !url || port === null || port > 65535 || pid === null || registeredAt === null) return null
  const branch = sOpt(raw.branch), healthPath = sOpt(raw.healthPath)
  return { host, script, project, branch, worktree, port, pid, ...(healthPath ? { healthPath } : {}), registeredAt, url }
}

function readRegistry(stateDir?: string): Array<ServiceRecord> {
  const filePath = registryFile(stateDir)
  if (!existsSync(filePath)) return []
  try {
    const parsed: unknown = JSON.parse(readFileSync(filePath, "utf8"))
    const rows = Array.isArray(parsed) ? parsed : isRecord(parsed) && Array.isArray(parsed.services) ? parsed.services : []
    return rows.map(parseServiceRecord).filter((r): r is ServiceRecord => r !== null).sort((a, b) => cmpStr(a.host, b.host))
  } catch { return [] }
}

function writeRegistryAtomic(stateDir: string | undefined, services: ReadonlyArray<ServiceRecord>): void {
  const target = registryFile(stateDir), dir = path.dirname(target)
  mkdirSync(dir, { recursive: true })
  const tmp = path.join(dir, `.services.json.${process.pid}.${Date.now()}.${Math.random().toString(36).slice(2, 8)}.tmp`)
  const sorted = [...services].sort((a, b) => cmpStr(a.host, b.host))
  let fd: number | null = null
  try {
    fd = openSync(tmp, "w", 0o644)
    writeFileSync(fd, `${JSON.stringify({ version: 1, services: sorted }, null, 2)}\n`, "utf8")
    fsyncSync(fd); closeSync(fd); fd = null
    renameSync(tmp, target)
  } catch (err) {
    if (fd !== null) try { closeSync(fd) } catch {}
    try { unlinkSync(tmp) } catch {}
    throw err
  }
}

function isPidAlive(pid: number): boolean {
  if (!Number.isInteger(pid) || pid <= 1) return false
  try { process.kill(pid, 0); return true } catch (err) { return (err as NodeJS.ErrnoException)?.code === "EPERM" }
}

/** Remove registry entries whose PIDs are no longer alive (`ESRCH`). */
export function reapDeadServices(stateDir?: string): { readonly removed: number; readonly services: ReadonlyArray<ServiceRecord> } {
  const all = readRegistry(stateDir), alive = all.filter((rec) => isPidAlive(rec.pid)), removed = all.length - alive.length
  if (removed > 0) writeRegistryAtomic(stateDir, alive)
  return { removed, services: alive }
}

/** Return sorted service records from `<stateDir>/services.json`, reaping dead PIDs by default. */
export function listServices(opts: { readonly stateDir?: string; readonly reap?: boolean } = {}): ReadonlyArray<ServiceRecord> {
  return opts.reap === false ? readRegistry(opts.stateDir) : reapDeadServices(opts.stateDir).services
}

function tryBindLoopbackPort(port: number): Promise<boolean> {
  return new Promise((resolve) => {
    const srv = net.createServer()
    srv.unref()
    srv.once("error", () => resolve(false))
    srv.listen(port, "127.0.0.1", () => srv.close(() => resolve(true)))
  })
}

/** Probe loopback TCP availability on `127.0.0.1` and return the first free port in `[rangeStart, rangeEnd]`. */
export async function allocatePort(opts: { readonly usedPorts?: Iterable<number>; readonly rangeStart?: number; readonly rangeEnd?: number } = {}): Promise<number> {
  const rangeStart = opts.rangeStart ?? 41000, rangeEnd = opts.rangeEnd ?? 49999
  if (validPort(rangeStart) === null || validPort(rangeEnd) === null || rangeStart > rangeEnd) throw new Error(`Invalid port range: ${rangeStart}-${rangeEnd}`)
  const used = new Set(opts.usedPorts ?? [])
  for (let port = rangeStart; port <= rangeEnd; port += 1) if (!used.has(port) && await tryBindLoopbackPort(port)) return port
  throw new Error(`No available loopback port in ${rangeStart}-${rangeEnd}`)
}

/** Register or refresh a local service in `<stateDir>/services.json` and return its env contract. */
export async function registerService(opts: {
  readonly script: string; readonly project: string; readonly branch?: string | null; readonly worktree?: string
  readonly port?: number; readonly pid?: number; readonly healthPath?: string; readonly stateDir?: string; readonly proxyPort?: number
}): Promise<RegisterServiceResult> {
  const host = buildServiceHost({ script: opts.script, branch: opts.branch, project: opts.project })
  const script = assertCleanText(opts.script, "script"), project = assertCleanText(opts.project, "project")
  const worktree = path.resolve(opts.worktree === undefined ? process.cwd() : assertCleanText(opts.worktree, "worktree"))
  const pid = opts.pid === undefined ? process.pid : asPosInt(opts.pid)
  if (pid === null) throw new Error("Invalid pid")
  const proxyPort = validPort(opts.proxyPort ?? DEFAULT_PROXY_PORT)
  if (proxyPort === null) throw new Error("Invalid proxyPort")
  const healthPath = opts.healthPath === undefined ? undefined : assertCleanText(opts.healthPath, "healthPath")
  if (healthPath !== undefined && (!healthPath.startsWith("/") || /\s/.test(healthPath))) throw new Error("Invalid healthPath")
  const branch = opts.branch !== undefined && opts.branch !== null ? sOpt(opts.branch) : null
  const { services } = reapDeadServices(opts.stateDir)
  const existing = services.find((rec) => rec.worktree === worktree && rec.script === script)
  const port = opts.port !== undefined ? validPort(opts.port) : existing ? existing.port : await allocatePort({ usedPorts: services.map((rec) => rec.port) })
  if (port === null) throw new Error("Invalid port")
  const url = `http://${host}:${proxyPort}`
  const record: ServiceRecord = { host, script, project, branch, worktree, port, pid, ...(healthPath ? { healthPath } : {}), registeredAt: Date.now(), url }
  const next = [...services.filter((rec) => !(rec.worktree === worktree && rec.script === script) && rec.host !== host), record]
  writeRegistryAtomic(opts.stateDir, next)
  return { record, env: { PORT: String(port), COORD_SERVICE_HOST: host, COORD_SERVICE_URL: url } }
}

/** Remove matching service entries atomically from `<stateDir>/services.json`. */
export function unregisterService(opts: { readonly host?: string; readonly worktree?: string; readonly script?: string; readonly stateDir?: string }): { readonly removed: number } {
  const host = sOpt(opts.host)?.toLowerCase() ?? null, rawWt = sOpt(opts.worktree), worktree = rawWt ? path.resolve(rawWt) : null, script = sOpt(opts.script)
  if (!host && !worktree && !script) return { removed: 0 }
  const all = readRegistry(opts.stateDir)
  const kept = all.filter((rec) => !((!host || rec.host === host) && (!worktree || rec.worktree === worktree) && (!script || rec.script === script)))
  const removed = all.length - kept.length
  if (removed > 0) writeRegistryAtomic(opts.stateDir, kept)
  return { removed }
}

/** Check loopback service health via HTTP GET (when `healthPath` is set) or TCP connect on `127.0.0.1`. */
export async function probeServiceHealth(rec: ServiceRecord, timeoutMs = 1500): Promise<"healthy" | "unhealthy"> {
  const port = validPort(rec.port)
  if (port === null) return "unhealthy"
  if (rec.healthPath && rec.healthPath.startsWith("/")) {
    try {
      const res = await fetch(`http://127.0.0.1:${port}${rec.healthPath}`, { method: "GET", signal: AbortSignal.timeout(timeoutMs), redirect: "manual" })
      await res.body?.cancel().catch(() => undefined)
      return res.ok ? "healthy" : "unhealthy"
    } catch { return "unhealthy" }
  }
  return new Promise((resolve) => {
    const sock = net.createConnection({ host: "127.0.0.1", port })
    const done = (status: "healthy" | "unhealthy") => { sock.destroy(); resolve(status) }
    sock.setTimeout(timeoutMs)
    sock.once("connect", () => done("healthy")).once("timeout", () => done("unhealthy")).once("error", () => done("unhealthy"))
  })
}

function stripHopByHop(headers: Headers, extraTokens = false): Headers {
  const extra = new Set<string>()
  if (extraTokens) {
    const conn = headers.get("connection")
    if (conn) for (const tok of conn.split(",")) { const t = tok.trim().toLowerCase(); if (t) extra.add(t) }
  }
  const out = new Headers()
  headers.forEach((value, key) => { const low = key.toLowerCase(); if (!HOP_BY_HOP.has(low) && !extra.has(low)) out.set(key, value) })
  return out
}

/** Start the loopback Host-routing HTTP reverse proxy with mtime-based hot reload and `/_coord/health`. */
export function startServiceProxy(opts: { readonly listenHost?: string; readonly listenPort?: number; readonly stateDir?: string; readonly timeoutMs?: number } = {}): ServiceProxyHandle {
  const listenHost = opts.listenHost ?? "127.0.0.1", listenPort = opts.listenPort ?? DEFAULT_PROXY_PORT, timeoutMs = opts.timeoutMs ?? 15000
  if (validPort(listenPort, 0) === null) throw new Error(`Invalid listenPort: ${listenPort}`)
  const regPath = registryFile(opts.stateDir)
  let cachedMtimeMs = -1, routeMap = new Map<string, ServiceRecord>()

  const syncRoutes = (force = false): void => {
    let mtimeMs = -1
    try { mtimeMs = statSync(regPath).mtimeMs } catch { routeMap.clear(); cachedMtimeMs = -1; return }
    if (!force && mtimeMs === cachedMtimeMs) return
    cachedMtimeMs = mtimeMs
    routeMap = new Map(readRegistry(opts.stateDir).map((rec) => [rec.host.toLowerCase(), rec]))
  }
  syncRoutes(true)
  const server = Bun.serve({
    hostname: listenHost, port: listenPort,
    async fetch(req: Request): Promise<Response> {
      const url = new URL(req.url, `http://${listenHost}:${server.port ?? listenPort}`)
      if (req.method === "GET" && url.pathname === "/_coord/health") {
        syncRoutes(true)
        const routes = await Promise.all([...routeMap.values()].map(async (rec) => ({ ...rec, health: await probeServiceHealth(rec) })))
        return Response.json({ ok: true, listen: `${listenHost}:${server.port ?? listenPort}`, routes })
      }
      const rawHost = req.headers.get("host") ?? url.host, reqHost = extractHost(rawHost)
      syncRoutes(false)
      let route = reqHost ? routeMap.get(reqHost) : undefined
      if (!route && reqHost) { syncRoutes(true); route = routeMap.get(reqHost) }
      if (!route) return Response.json({ error: "unknown_service_host" }, { status: 502 })
      const port = validPort(route.port)
      if (port === null) return Response.json({ error: "invalid_upstream_port" }, { status: 502 })
      const outHeaders = stripHopByHop(req.headers, true)
      outHeaders.delete("host")
      if (rawHost) outHeaders.set("x-forwarded-host", rawHost)
      outHeaders.set("x-forwarded-proto", url.protocol.replace(/:$/, "") || "http")
      try {
        const upRes = await fetch(`http://127.0.0.1:${port}${url.pathname}${url.search}`, {
          method: req.method, headers: outHeaders, body: req.method === "GET" || req.method === "HEAD" ? undefined : req.body,
          redirect: "manual", signal: AbortSignal.timeout(timeoutMs),
        })
        return new Response(upRes.body, { status: upRes.status, statusText: upRes.statusText, headers: stripHopByHop(upRes.headers) })
      } catch (err) {
        const isTimeout = err instanceof Error && (err.name === "TimeoutError" || err.name === "AbortError")
        return Response.json({ error: isTimeout ? "upstream_timeout" : "upstream_error" }, { status: isTimeout ? 504 : 502 })
      }
    },
  })
  return { port: server.port ?? listenPort, host: listenHost, stop: async () => { await server.stop(true) } }
}
