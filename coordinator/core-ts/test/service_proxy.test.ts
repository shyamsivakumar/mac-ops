import { afterEach, describe, expect, spyOn, test } from "bun:test"
import { createHash } from "node:crypto"
import { existsSync, mkdtempSync, readFileSync, rmSync } from "node:fs"
import net from "node:net"
import os from "node:os"
import path from "node:path"
import {
  allocatePort,
  buildServiceHost,
  listServices,
  probeServiceHealth,
  reapDeadServices,
  registerService,
  startServiceProxy,
  unregisterService,
  type ServiceProxyHandle,
} from "../src/service_proxy"

const tempDirs: Array<string> = []
const activeServers: Array<{ stop: (close?: boolean) => unknown }> = []
const activeProxies: Array<ServiceProxyHandle> = []
const activeNetServers: Array<net.Server> = []

const makeTempDir = (prefix = "coord-service-proxy-"): string => {
  const dir = mkdtempSync(path.join(os.tmpdir(), prefix))
  tempDirs.push(dir)
  return dir
}

afterEach(async () => {
  while (activeProxies.length > 0) await activeProxies.pop()!.stop().catch(() => undefined)
  while (activeServers.length > 0) await Promise.resolve(activeServers.pop()!.stop(true)).catch(() => undefined)
  while (activeNetServers.length > 0) {
    const srv = activeNetServers.pop()!
    await new Promise<void>((resolve) => srv.close(() => resolve()))
  }
  while (tempDirs.length > 0) rmSync(tempDirs.pop()!, { recursive: true, force: true })
})

function findDeadPid(): number {
  for (let pid = 900_000; pid < 999_999; pid += 1) {
    try { process.kill(pid, 0) } catch (err) { if ((err as NodeJS.ErrnoException).code === "ESRCH") return pid }
  }
  throw new Error("Could not find unused PID")
}

async function listenTcpOnLoopback(): Promise<number> {
  return new Promise((resolve, reject) => {
    const srv = net.createServer()
    srv.once("error", reject)
    srv.listen(0, "127.0.0.1", () => {
      activeNetServers.push(srv)
      const addr = srv.address()
      resolve(typeof addr === "object" && addr ? addr.port : 0)
    })
  })
}

describe("buildServiceHost", () => {
  test("sanitizes segments and omits main/master/empty branch", () => {
    expect(buildServiceHost({ script: "Web_App", branch: "Feat/Auth_Flow", project: "Mac.Ops" })).toBe(
      "web-app--feat-auth-flow--mac-ops.localhost",
    )
    expect(buildServiceHost({ script: "--api--", project: "_core_" })).toBe("api--core.localhost")
    expect(buildServiceHost({ script: "api", branch: "", project: "core" })).toBe("api--core.localhost")
    expect(buildServiceHost({ script: "api", branch: "main", project: "core" })).toBe("api--core.localhost")
    expect(buildServiceHost({ script: "api", branch: "  MASTER ", project: "core" })).toBe("api--core.localhost")
  })

  test("enforces RFC-1123 63-char cap with deterministic SHA-256 suffix", () => {
    const exact63 = buildServiceHost({ script: "a".repeat(20), branch: "b".repeat(19), project: "c".repeat(20) })
    expect(exact63.replace(/\.localhost$/, "").length).toBe(63)
    expect(exact63).toBe(`${"a".repeat(20)}--${"b".repeat(19)}--${"c".repeat(20)}.localhost`)

    const rawA = `${"web".repeat(10)}--${"feature-branch-alpha".repeat(2)}--mac-ops`
    const rawB = `${"web".repeat(10)}--${"feature-branch-alpha".repeat(2)}--mac-ops-2`
    const hostA = buildServiceHost({ script: "web".repeat(10), branch: "feature-branch-alpha".repeat(2), project: "mac-ops" })
    const hostA2 = buildServiceHost({ script: "web".repeat(10), branch: "feature-branch-alpha".repeat(2), project: "mac-ops" })
    const hostB = buildServiceHost({ script: "web".repeat(10), branch: "feature-branch-alpha".repeat(2), project: "mac-ops-2" })
    const labelA = hostA.replace(/\.localhost$/, "")
    const expectedHash = createHash("sha256").update(rawA).digest("hex").slice(0, 8)
    expect(labelA.length).toBe(63)
    expect(labelA).toBe(`${rawA.slice(0, 54)}-${expectedHash}`)
    expect(hostA).toBe(hostA2)
    expect(hostA).not.toBe(hostB)
    expect(rawB.length).toBeGreaterThan(63)
  })

  test("throws on empty/invalid inputs or control/null chars", () => {
    expect(() => buildServiceHost({ script: "", project: "app" })).toThrow()
    expect(() => buildServiceHost({ script: "---", project: "app" })).toThrow()
    expect(() => buildServiceHost({ script: "web", project: "   " })).toThrow()
    expect(() => buildServiceHost({ script: "web\x00", project: "app" })).toThrow()
    expect(() => buildServiceHost({ script: "web", project: "app\n" })).toThrow()
    expect(() => buildServiceHost({ script: "web", branch: "feat\x1b", project: "app" })).toThrow()
  })
})

describe("allocatePort", () => {
  test("skips usedPorts and already-bound TCP ports on 127.0.0.1", async () => {
    const busyPort = await listenTcpOnLoopback()
    const base = busyPort
    const picked = await allocatePort({
      usedPorts: [base - 1, base + 1],
      rangeStart: Math.max(1024, base - 1),
      rangeEnd: Math.min(65535, base + 10),
    })
    expect(picked).not.toBe(busyPort)
    expect(picked).not.toBe(base - 1)
    expect(picked).not.toBe(base + 1)
    expect(picked).toBeGreaterThanOrEqual(Math.max(1024, base - 1))
  })

  test("throws when range is exhausted", async () => {
    const busyPort = await listenTcpOnLoopback()
    await expect(allocatePort({ usedPorts: [busyPort], rangeStart: busyPort, rangeEnd: busyPort })).rejects.toThrow()
  })
})

describe("registry lifecycle: register, list, reap, unregister", () => {
  test("persists atomically, reuses live port idempotently, reaps ESRCH and keeps EPERM", async () => {
    const stateDir = makeTempDir()
    const wt1 = path.join(stateDir, "wt1")
    const wt2 = path.join(stateDir, "wt2")

    const first = await registerService({ script: "web", project: "demo", branch: "feat/one", worktree: wt1, stateDir })
    expect(first.record.host).toBe("web--feat-one--demo.localhost")
    expect(first.env).toEqual({
      PORT: String(first.record.port),
      COORD_SERVICE_HOST: "web--feat-one--demo.localhost",
      COORD_SERVICE_URL: `http://web--feat-one--demo.localhost:14789`,
    })
    expect(existsSync(path.join(stateDir, "services.json"))).toBe(true)

    // Idempotent for same live (worktree, script)
    const second = await registerService({ script: "web", project: "demo", branch: "feat/one", worktree: wt1, stateDir })
    expect(second.record.port).toBe(first.record.port)

    // Different worktree gets a non-colliding port
    const other = await registerService({ script: "web", project: "demo", branch: "feat/two", worktree: wt2, stateDir })
    expect(other.record.port).not.toBe(first.record.port)

    // Dead PID is preserved when reap: false and removed on reapDeadServices / listServices()
    const deadPid = findDeadPid()
    await registerService({ script: "worker", project: "demo", branch: "dead", worktree: wt2, pid: deadPid, stateDir })
    expect(listServices({ stateDir, reap: false }).map((r) => r.script)).toContain("worker")
    const reaped = reapDeadServices(stateDir)
    expect(reaped.removed).toBe(1)
    expect(listServices({ stateDir }).map((r) => r.script)).not.toContain("worker")

    // EPERM is treated as alive
    const killSpy = spyOn(process, "kill").mockImplementation(() => {
      const err = new Error("Operation not permitted") as NodeJS.ErrnoException
      err.code = "EPERM"
      throw err
    })
    try {
      expect(reapDeadServices(stateDir).removed).toBe(0)
      expect(listServices({ stateDir }).length).toBe(2)
    } finally {
      killSpy.mockRestore()
    }

    // Unregister by host and by worktree
    expect(unregisterService({ stateDir })).toEqual({ removed: 0 })
    expect(unregisterService({ host: first.record.host, stateDir })).toEqual({ removed: 1 })
    expect(unregisterService({ worktree: wt2, script: "web", stateDir })).toEqual({ removed: 1 })
    expect(listServices({ stateDir })).toEqual([])

    const rawDisk = JSON.parse(readFileSync(path.join(stateDir, "services.json"), "utf8"))
    expect(rawDisk.services).toEqual([])
  })
})

describe("startServiceProxy and probeServiceHealth", () => {
  test("routes Host requests, strips hop-by-hop headers, serves /_coord/health, hot reloads, and fails closed", async () => {
    const stateDir = makeTempDir()
    const upstreamA = Bun.serve({
      hostname: "127.0.0.1",
      port: 0,
      fetch(req) {
        const url = new URL(req.url)
        if (url.pathname === "/healthz") return Response.json({ ok: true })
        return Response.json(
          {
            service: "A",
            path: url.pathname + url.search,
            xForwardedHost: req.headers.get("x-forwarded-host"),
            xForwardedProto: req.headers.get("x-forwarded-proto"),
            conn: req.headers.get("connection"),
            keepAlive: req.headers.get("keep-alive"),
            proxyAuth: req.headers.get("proxy-authorization"),
            proxyAuthenticate: req.headers.get("proxy-authenticate"),
            te: req.headers.get("te"),
            trailers: req.headers.get("trailers"),
            upgrade: req.headers.get("upgrade"),
            customHop: req.headers.get("x-custom-hop"),
            kept: req.headers.get("x-kept"),
          },
          { headers: { "x-up": "yes", "keep-alive": "timeout=5", connection: "keep-alive", "proxy-authenticate": "Basic" } },
        )
      },
    })
    activeServers.push(upstreamA)

    const upstreamC = Bun.serve({
      hostname: "127.0.0.1",
      port: 0,
      async fetch(req) {
        return Response.json({ service: "C", method: req.method, body: await req.text() })
      },
    })
    activeServers.push(upstreamC)

    const slowUpstream = Bun.serve({
      hostname: "127.0.0.1",
      port: 0,
      async fetch() {
        await Bun.sleep(250)
        return new Response("late")
      },
    })
    activeServers.push(slowUpstream)

    const proxy = startServiceProxy({ stateDir, listenPort: 0, timeoutMs: 75 })
    activeProxies.push(proxy)

    const regA = await registerService({
      script: "api",
      project: "demo",
      branch: "feat/proxy",
      worktree: path.join(stateDir, "wt-a"),
      port: upstreamA.port!,
      healthPath: "/healthz",
      proxyPort: proxy.port,
      stateDir,
    })

    // Host routing + hop-by-hop stripping + forwarded headers (hot-reloaded after proxy started)
    const res = await fetch(`http://127.0.0.1:${proxy.port}/hello?x=1`, {
      headers: {
        Host: `${regA.record.host}:${proxy.port}`,
        Connection: "x-custom-hop, keep-alive",
        "Keep-Alive": "timeout=10",
        "Proxy-Authorization": "Basic secret",
        "Proxy-Authenticate": "Bearer",
        TE: "trailers",
        Trailers: "X-Checksum",
        Upgrade: "websocket",
        "X-Custom-Hop": "drop-me",
        "X-Kept": "ok",
      },
    })
    expect(res.status).toBe(200)
    expect(res.headers.get("x-up")).toBe("yes")
    expect(res.headers.get("keep-alive")).toBeNull()
    expect(res.headers.get("proxy-authenticate")).toBeNull()
    const body = await res.json() as Record<string, unknown>
    expect(String(body.conn ?? "")).not.toContain("x-custom-hop")
    delete body.conn
    expect(body).toEqual({
      service: "A",
      path: "/hello?x=1",
      xForwardedHost: `${regA.record.host}:${proxy.port}`,
      xForwardedProto: "http",
      keepAlive: null,
      proxyAuth: null,
      proxyAuthenticate: null,
      te: null,
      trailers: null,
      upgrade: null,
      customHop: null,
      kept: "ok",
    })

    // Second upstream registered dynamically routes POST body cleanly
    const regC = await registerService({
      script: "post",
      project: "demo",
      branch: "feat/c",
      worktree: path.join(stateDir, "wt-c"),
      port: upstreamC.port!,
      proxyPort: proxy.port,
      stateDir,
    })
    const postRes = await fetch(`http://127.0.0.1:${proxy.port}/submit`, {
      method: "POST",
      headers: { Host: regC.record.host, "content-type": "application/json" },
      body: JSON.stringify({ hello: "world" }),
    })
    expect(postRes.status).toBe(200)
    expect(await postRes.json()).toEqual({ service: "C", method: "POST", body: '{"hello":"world"}' })

    // Unknown Host returns 502 JSON and never echoes untrusted host
    const evilHost = "<script>alert(1)</script>.localhost"
    const unk = await fetch(`http://127.0.0.1:${proxy.port}/`, { headers: { Host: evilHost } })
    expect(unk.status).toBe(502)
    const unkText = await unk.text()
    expect(JSON.parse(unkText)).toEqual({ error: "unknown_service_host" })
    expect(unkText).not.toContain("<script>")

    // Hot reload new route + /_coord/health
    const deadPort = await allocatePort({ rangeStart: 42000, rangeEnd: 42100 })
    const regB = await registerService({
      script: "web",
      project: "demo",
      worktree: path.join(stateDir, "wt-b"),
      port: deadPort,
      proxyPort: proxy.port,
      stateDir,
    })
    const healthRes = await fetch(`http://127.0.0.1:${proxy.port}/_coord/health`)
    expect(healthRes.status).toBe(200)
    const healthJson = await healthRes.json() as { ok: boolean; listen: string; routes: Array<{ host: string; health: string }> }
    expect(healthJson.ok).toBe(true)
    expect(healthJson.listen).toBe(`127.0.0.1:${proxy.port}`)
    expect(healthJson.routes.find((r) => r.host === regA.record.host)?.health).toBe("healthy")
    expect(healthJson.routes.find((r) => r.host === regB.record.host)?.health).toBe("unhealthy")

    // Upstream failure -> 502
    const downRes = await fetch(`http://127.0.0.1:${proxy.port}/`, { headers: { Host: regB.record.host } })
    expect(downRes.status).toBe(502)

    // Upstream timeout -> 504
    const regSlow = await registerService({
      script: "slow",
      project: "demo",
      worktree: path.join(stateDir, "wt-slow"),
      port: slowUpstream.port!,
      proxyPort: proxy.port,
      stateDir,
    })
    expect(await probeServiceHealth(regSlow.record)).toBe("healthy")
    const timeoutRes = await fetch(`http://127.0.0.1:${proxy.port}/`, { headers: { Host: regSlow.record.host } })
    expect(timeoutRes.status).toBe(504)
    expect(await timeoutRes.json()).toEqual({ error: "upstream_timeout" })
  })
})
