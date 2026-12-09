import { afterEach, describe, expect, test } from "bun:test"
import { mkdtempSync, rmSync, writeFileSync } from "node:fs"
import os from "node:os"
import path from "node:path"
import {
  DEFAULT_TEMPLATE,
  loadTicketsConfig,
  runTicketCli,
  validateTicketBody,
  type GhFn
} from "../src/ticket"

const tempDirs: Array<string> = []
const makeTempDir = (): string => {
  const dir = mkdtempSync(path.join(os.tmpdir(), "coord-ticket-test-"))
  tempDirs.push(dir)
  return dir
}

afterEach(() => {
  while (tempDirs.length > 0) {
    const dir = tempDirs.pop()
    if (dir) rmSync(dir, { recursive: true, force: true })
  }
})

const buildValidBody = (opts?: {
  readonly scopeFiles?: ReadonlyArray<string>
  readonly sizeLine?: string
  readonly omitSection?: string
  readonly emptySection?: string
  readonly commentOnlySection?: string
  readonly useCommaHeading?: boolean
}): string => {
  const files = opts?.scopeFiles ?? ["coordinator/core-ts/src/ticket.ts", "coordinator/core-ts/test/ticket.test.ts"]
  const sizeLine = opts?.sizeLine ?? "Size: 120 code lines across 2 files"
  const parts: Array<string> = []

  for (const section of DEFAULT_TEMPLATE) {
    if (section === opts?.omitSection) continue
    const heading = opts?.useCommaHeading && section === "Data/secrets and stop conditions"
      ? "Data, secrets and stop conditions"
      : section
    if (section === opts?.emptySection) {
      parts.push(`## ${heading}\n`)
      continue
    }
    if (section === opts?.commentOnlySection) {
      parts.push(`## ${heading}\n<!-- placeholder only -->\n`)
      continue
    }
    if (section === "Scope and non-goals") {
      const fileLines = files.map((f) => `- \`${f}\``).join("\n")
      parts.push(`## ${heading}\nIn:\n${fileLines}\nOut:\n- Unrelated modules\n${sizeLine}`)
      continue
    }
    if (section === "Empirical proof") {
      parts.push(`## ${heading}\nBe empirical. Prove it empirically.\nProof command: \`bun test test/ticket.test.ts\``)
      continue
    }
    parts.push(`## ${heading}\nDetails for ${section}.`)
  }
  return parts.join("\n\n")
}

describe("native ticket CLI (src/ticket.ts)", () => {
  test("validate accepts valid body via --body and --file with repo tickets.json", async () => {
    const body = buildValidBody({ useCommaHeading: true })
    const resBody = await runTicketCli(["validate", "--body", body, "--json"])
    expect(resBody.code).toBe(0)
    const parsed = JSON.parse(resBody.stdout!)
    expect(parsed.ok).toBe(true)
    expect(parsed.missingSections).toEqual([])
    expect(parsed.emptySections).toEqual([])
    expect(parsed.codeFiles).toEqual(["coordinator/core-ts/src/ticket.ts", "coordinator/core-ts/test/ticket.test.ts"])
    expect(parsed.codeLines).toBe(120)
    expect(parsed.maxCodeFiles).toBe(3)
    expect(parsed.maxCodeLines).toBe(150)

    const dir = makeTempDir()
    const bodyFile = path.join(dir, "ticket.md")
    writeFileSync(bodyFile, body, "utf8")
    const resFile = await runTicketCli(["validate", "--file", bodyFile])
    expect(resFile.code).toBe(0)
    expect(resFile.stdout).toContain("VALID")
  })

  test("validate refuses missing, empty, and comment-only template sections", async () => {
    const missingBody = buildValidBody({ omitSection: "Rollback" })
    const resMissing = await runTicketCli(["validate", "--body", missingBody, "--json"])
    expect(resMissing.code).toBe(1)
    const missingJson = JSON.parse(resMissing.stdout!)
    expect(missingJson.ok).toBe(false)
    expect(missingJson.missingSections).toEqual(["Rollback"])

    const emptyBody = buildValidBody({ emptySection: "Failure behavior" })
    const resEmpty = await runTicketCli(["validate", "--body", emptyBody, "--json"])
    expect(resEmpty.code).toBe(1)
    expect(JSON.parse(resEmpty.stdout!).emptySections).toEqual(["Failure behavior"])

    const commentBody = buildValidBody({ commentOnlySection: "Must not cause" })
    const resComment = await runTicketCli(["validate", "--body", commentBody, "--json"])
    expect(resComment.code).toBe(1)
    expect(JSON.parse(resComment.stdout!).emptySections).toEqual(["Must not cause"])
  })

  test("validate enforces limits.maxCodeFiles and limits.maxCodeLines and respects --config", async () => {
    const tooManyFilesBody = buildValidBody({
      scopeFiles: ["src/a.ts", "src/b.ts", "src/c.ts", "src/d.ts"]
    })
    const resFiles = await runTicketCli(["validate", "--body", tooManyFilesBody, "--json"])
    expect(resFiles.code).toBe(1)
    expect(JSON.parse(resFiles.stdout!).errors[0]).toContain("4 code files, cap is 3")

    const tooManyLinesBody = buildValidBody({
      sizeLine: "Size: 220 code lines across 2 files"
    })
    const resLines = await runTicketCli(["validate", "--body", tooManyLinesBody, "--json"])
    expect(resLines.code).toBe(1)
    expect(JSON.parse(resLines.stdout!).errors[0]).toContain("220 code lines, cap is 150")

    // Custom config raises limits and uses custom template
    const dir = makeTempDir()
    const cfgPath = path.join(dir, "tickets.json")
    writeFileSync(
      cfgPath,
      JSON.stringify({
        template: ["Goal and why", "Scope and non-goals"],
        limits: { maxCodeFiles: 5, maxCodeLines: 300 }
      }),
      "utf8"
    )
    const customRes = await runTicketCli([
      "validate",
      "--body",
      "## Goal and why\nShip feature\n\n## Scope and non-goals\nIn:\n- src/a.ts\n- src/b.ts\n- src/c.ts\n- src/d.ts\nSize: 220 code lines",
      "--config",
      cfgPath,
      "--json"
    ])
    expect(customRes.code).toBe(0)
    expect(JSON.parse(customRes.stdout!).ok).toBe(true)
  })

  test("validate handles missing file/config cleanly without traceback", async () => {
    const missingFile = await runTicketCli(["validate", "--file", "/nonexistent/path/body.md"])
    expect(missingFile.code).toBe(1)
    expect(missingFile.stderr).toContain("cannot read body file")

    const missingCfg = await runTicketCli(["validate", "--body", "hi", "--config", "/nonexistent/tickets.json"])
    expect(missingCfg.code).toBe(1)
    expect(missingCfg.stderr).toContain("cannot read config")
  })

  test("validateUnit helper handles deletion-only and type:large", async () => {
    const cfg = await loadTicketsConfig()
    const oversized = buildValidBody({
      scopeFiles: ["src/a.ts", "src/b.ts", "src/c.ts", "src/d.ts"],
      sizeLine: "Size: 250 code lines"
    })
    expect(validateTicketBody(oversized, cfg).ok).toBe(false)
    expect(validateTicketBody(oversized, cfg, { labels: ["type:large"] }).ok).toBe(true)

    const deletionOnly = buildValidBody({
      scopeFiles: ["src/a.ts", "src/b.ts", "src/c.ts", "src/d.ts"],
      sizeLine: "Size: deletion-only (0 unwiring lines, 4 files deleted)"
    })
    expect(validateTicketBody(deletionOnly, cfg).ok).toBe(true)
  })

  test("list queries gh with repo and label filters without shell calls", async () => {
    const calls: Array<ReadonlyArray<string>> = []
    const ghFn: GhFn = async (args) => {
      calls.push(args)
      return [
        0,
        JSON.stringify([
          {
            number: 42,
            title: "MO-42 · Native ticket CLI",
            state: "OPEN",
            labels: [{ name: "stage:todo" }, { name: "priority:1" }, { name: "type:standard" }],
            url: "https://github.com/shyamsivakumar/mac-ops/issues/42",
            updatedAt: "2026-12-09T18:00:00Z"
          }
        ])
      ] as const
    }

    const res = await runTicketCli(
      ["list", "--repo", "shyamsivakumar/mac-ops", "--label", "stage:todo", "--json"],
      { ghFn }
    )
    expect(res.code).toBe(0)
    expect(calls).toEqual([
      [
        "issue",
        "list",
        "-R",
        "shyamsivakumar/mac-ops",
        "--label",
        "stage:todo",
        "--state",
        "open",
        "--json",
        "number,title,state,labels,url,updatedAt",
        "--limit",
        "100"
      ]
    ])
    const payload = JSON.parse(res.stdout!)
    expect(payload.count).toBe(1)
    expect(payload.issues[0].number).toBe(42)
    expect(payload.issues[0].stage).toBe("todo")
    expect(payload.issues[0].priority).toBe("1")
    expect(payload.issues[0].type).toBe("standard")
  })

  test("view fetches issue details and rejects invalid issue numbers", async () => {
    const calls: Array<ReadonlyArray<string>> = []
    const ghFn: GhFn = async (args) => {
      calls.push(args)
      return [
        0,
        JSON.stringify({
          number: 77,
          title: "MO-77 · Test view",
          body: "Ticket body",
          state: "OPEN",
          labels: [{ name: "stage:started" }],
          comments: [],
          url: "https://github.com/shyamsivakumar/mac-ops/issues/77"
        })
      ] as const
    }

    const res = await runTicketCli(["view", "77", "--repo", "shyamsivakumar/mac-ops", "--json"], { ghFn })
    expect(res.code).toBe(0)
    expect(calls[0]).toEqual([
      "issue",
      "view",
      "77",
      "-R",
      "shyamsivakumar/mac-ops",
      "--json",
      "number,title,body,state,labels,comments,url,createdAt,updatedAt"
    ])
    expect(JSON.parse(res.stdout!).title).toBe("MO-77 · Test view")

    const bad = await runTicketCli(["view", "notanumber"], { ghFn })
    expect(bad.code).toBe(1)
    expect(calls.length).toBe(1)
  })

  test("status summarizes open issues by stage, priority, and type", async () => {
    const ghFn: GhFn = async () => [
      0,
      JSON.stringify([
        { number: 1, title: "MO-1", state: "OPEN", labels: [{ name: "stage:todo" }, { name: "priority:1" }, { name: "type:standard" }] },
        { number: 2, title: "MO-2", state: "OPEN", labels: [{ name: "stage:started" }, { name: "priority:2" }, { name: "type:chore" }] },
        { number: 3, title: "MO-3", state: "OPEN", labels: [{ name: "stage:todo" }, { name: "type:standard" }] }
      ])
    ] as const

    const res = await runTicketCli(["status", "--repo", "shyamsivakumar/mac-ops", "--json"], { ghFn })
    expect(res.code).toBe(0)
    const parsed = JSON.parse(res.stdout!)
    expect(parsed.total).toBe(3)
    expect(parsed.byStage).toEqual({ todo: 2, started: 1 })
    expect(parsed.byPriority).toEqual({ "1": 1, "2": 1, none: 1 })
    expect(parsed.byType).toEqual({ standard: 2, chore: 1 })
  })

  test("open rejects invalid template before gh call, skips gh on --dry-run, and passes untrusted text safely as argv", async () => {
    const calls: Array<ReadonlyArray<string>> = []
    const ghFn: GhFn = async (args) => {
      calls.push(args)
      return [0, "https://github.com/shyamsivakumar/mac-ops/issues/999\n"] as const
    }

    // 1. Template rejection: never invokes ghFn
    const badBody = buildValidBody({ omitSection: "Gate" })
    const rejected = await runTicketCli(
      ["open", "--repo", "shyamsivakumar/mac-ops", "--title", "MO-999 · Bad", "--body", badBody],
      { ghFn }
    )
    expect(rejected.code).toBe(1)
    expect(rejected.stderr).toContain("template section 'Gate' is missing")
    expect(calls.length).toBe(0)

    // 2. --dry-run with valid --body-file: never invokes ghFn
    const dir = makeTempDir()
    const bodyFile = path.join(dir, "open.md")
    const untrustedTitle = "MO-999 · $(touch /tmp/pwned); `echo nope`"
    const validBody = buildValidBody()
    writeFileSync(bodyFile, validBody, "utf8")

    const dry = await runTicketCli(
      [
        "open",
        "--repo",
        "shyamsivakumar/mac-ops",
        "--title",
        untrustedTitle,
        "--body-file",
        bodyFile,
        "--labels",
        "stage:todo,priority:2",
        "--dry-run",
        "--json"
      ],
      { ghFn }
    )
    expect(dry.code).toBe(0)
    const dryJson = JSON.parse(dry.stdout!)
    expect(dryJson.dryRun).toBe(true)
    expect(dryJson.url).toBeNull()
    expect(calls.length).toBe(0)

    // 3. Live open passes exact argv array without shell interpolation
    const live = await runTicketCli(
      [
        "open",
        "--repo",
        "shyamsivakumar/mac-ops",
        "--title",
        untrustedTitle,
        "--body-file",
        bodyFile,
        "--labels",
        "stage:todo,priority:2",
        "--json"
      ],
      { ghFn }
    )
    expect(live.code).toBe(0)
    const liveJson = JSON.parse(live.stdout!)
    expect(liveJson.dryRun).toBe(false)
    expect(liveJson.url).toBe("https://github.com/shyamsivakumar/mac-ops/issues/999")
    expect(calls).toEqual([
      [
        "issue",
        "create",
        "-R",
        "shyamsivakumar/mac-ops",
        "--title",
        untrustedTitle,
        "--body",
        validBody,
        "--label",
        "stage:todo,priority:2"
      ]
    ])
  })

  test("close supports --dry-run no-op and live close with --comment", async () => {
    const calls: Array<ReadonlyArray<string>> = []
    const ghFn: GhFn = async (args) => {
      calls.push(args)
      return [0, "Closed issue #88\n"] as const
    }

    const dry = await runTicketCli(
      ["close", "88", "--repo", "shyamsivakumar/mac-ops", "--comment", "Merged", "--dry-run", "--json"],
      { ghFn }
    )
    expect(dry.code).toBe(0)
    expect(JSON.parse(dry.stdout!).dryRun).toBe(true)
    expect(calls.length).toBe(0)

    const live = await runTicketCli(
      ["close", "88", "--repo", "shyamsivakumar/mac-ops", "--comment", "Merged", "--json"],
      { ghFn }
    )
    expect(live.code).toBe(0)
    const liveJson = JSON.parse(live.stdout!)
    expect(liveJson.dryRun).toBe(false)
    expect(liveJson.number).toBe(88)
    expect(calls).toEqual([["issue", "close", "88", "-R", "shyamsivakumar/mac-ops", "--comment", "Merged"]])

    const failGh: GhFn = async () => [1, "issue not found"] as const
    const failed = await runTicketCli(["close", "88", "--repo", "shyamsivakumar/mac-ops"], { ghFn: failGh })
    expect(failed.code).toBe(1)
    expect(failed.stderr).toContain("gh failed (exit 1): issue not found")
  })
})
