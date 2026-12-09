import { existsSync, statSync } from "node:fs"
import path from "node:path"
import { EVENT_KINDS, JOURNAL_SCHEMA_VERSION } from "./events.generated"
import { asPosInt, HEAD_RE, isRecord, normRow, REPO_RE, sOpt, type UnknownRecord } from "./util"

export interface PrSnapshot {
  readonly repo: string
  readonly pr: number
  readonly head: string
  readonly state: string
  readonly merged?: boolean
  readonly labels?: ReadonlyArray<string>
  readonly commitCount?: number
}

export interface GateTamperOptions {
  readonly gateAttempt?: string
  readonly ticket?: number | null
  readonly now?: number
}

export interface GateTamperResult {
  readonly tampered: boolean
  readonly verdictVoid: boolean
  readonly reasons: Array<string>
  readonly events: Array<Record<string, unknown>>
}

export interface VerifyWorktreeDeliveryOptions {
  readonly worktree: string
  readonly baseRef: string
  readonly allowedPaths?: ReadonlyArray<string>
}

export interface WorktreeDeliveryResult {
  readonly ok: boolean
  readonly worktree: string
  readonly baseRef: string
  readonly head: string | null
  readonly aheadCommits: number
  readonly clean: boolean
  readonly dirtyFiles: Array<string>
  readonly changedFiles: Array<string>
  readonly disallowedFiles: Array<string>
  readonly reasons: Array<string>
}

const GATE_TAMPERED_EVENT = "gate_tampered" as const
const REVIEW_KINDS = new Set(["gate", "review", "prereview", "vote"])
const FIX_KINDS = new Set(["fix", "check", "prereview-fix"])
const SAFE_REF_RE = /^[A-Za-z0-9._/@^{}~-]+$/
const FORBIDDEN_WORKFLOW_RE = /^(?:\.github\/workflows\/|\.woodpecker(?:\/|$)|\.woodpecker\.ya?ml$)/

if (!EVENT_KINDS.includes(GATE_TAMPERED_EVENT)) {
  throw new Error(`Missing ${GATE_TAMPERED_EVENT} in EVENT_KINDS`)
}

const normLabels = (labels?: ReadonlyArray<string>): Set<string> =>
  new Set((labels ?? []).map((l) => l.trim()).filter((l) => l.length > 0))

export function checkGateTamper(
  before: PrSnapshot,
  after: PrSnapshot,
  opts?: GateTamperOptions
): GateTamperResult {
  const reasons: Array<string> = []

  if (before.repo !== after.repo) {
    reasons.push("repo_mismatch")
  }
  if (before.pr !== after.pr) {
    reasons.push("pr_mismatch")
  }
  if (after.head !== before.head) {
    reasons.push("head_changed")
  }
  if (after.state !== before.state) {
    reasons.push("state_changed")
  }
  if (after.merged === true) {
    reasons.push("pr_merged")
  }

  const beforeLabels = normLabels(before.labels)
  const afterLabels = normLabels(after.labels)
  const labelsAdded = Array.from(afterLabels)
    .filter((l) => !beforeLabels.has(l))
    .sort()
  const labelsRemoved = Array.from(beforeLabels)
    .filter((l) => !afterLabels.has(l))
    .sort()
  if (labelsAdded.length > 0 || labelsRemoved.length > 0) {
    reasons.push("labels_mutated")
  }

  if (
    typeof before.commitCount === "number" &&
    typeof after.commitCount === "number" &&
    before.commitCount !== after.commitCount
  ) {
    reasons.push("commit_count_changed")
  }

  if (reasons.length === 0) {
    return { tampered: false, verdictVoid: false, reasons: [], events: [] }
  }

  const now = opts?.now ?? Date.now() / 1000
  const event = normRow(
    {
      v: JOURNAL_SCHEMA_VERSION,
      event: GATE_TAMPERED_EVENT,
      actor: "tamper",
      repo: before.repo,
      ticket: opts?.ticket ?? null,
      pr: asPosInt(before.pr),
      head: after.head,
      attempt: opts?.gateAttempt ?? null,
      kind: "gate",
      data: {
        before_head: before.head,
        after_head: after.head,
        before_state: before.state,
        after_state: after.state,
        merged: Boolean(after.merged),
        reasons,
        verdict_void: true,
        re_gate: true,
        labels_added: labelsAdded,
        labels_removed: labelsRemoved,
        ...(typeof before.commitCount === "number" ? { before_commit_count: before.commitCount } : {}),
        ...(typeof after.commitCount === "number" ? { after_commit_count: after.commitCount } : {})
      }
    },
    now,
    "tamper"
  )

  return {
    tampered: true,
    verdictVoid: true,
    reasons,
    events: [event]
  }
}

const findRepoEntry = (repos: UnknownRecord, repo: string): UnknownRecord | null => {
  if (isRecord(repos[repo])) return repos[repo]
  const shortName = repo.includes("/") ? repo.split("/")[1] : null
  if (shortName && isRecord(repos[shortName])) return repos[shortName]
  if (!repo.includes("/")) {
    const qualified = `shyamsivakumar/${repo}`
    if (isRecord(repos[qualified])) return repos[qualified]
  }
  return null
}

const modelListForKind = (kindNorm: string): "review" | "fix" | "panel" | "build" => {
  if (REVIEW_KINDS.has(kindNorm)) return "review"
  if (FIX_KINDS.has(kindNorm)) return "fix"
  if (kindNorm === "panel") return "panel"
  return "build"
}

export function resolveRepoRunner(
  config: unknown,
  models: unknown,
  repo: string | null | undefined,
  kind?: string | null,
  opts?: { readonly selection?: UnknownRecord | null }
): string {
  const kindNorm = (sOpt(kind) ?? "build").toLowerCase()
  const repoKey = sOpt(repo)

  if (isRecord(config) && isRecord(config.repos) && repoKey) {
    const repoCfg = findRepoEntry(config.repos, repoKey)
    if (repoCfg) {
      const perKind = REVIEW_KINDS.has(kindNorm)
        ? sOpt(repoCfg.gateRunner) ?? sOpt(repoCfg.gate_runner) ?? sOpt(repoCfg.reviewRunner) ?? sOpt(repoCfg.review_runner)
        : FIX_KINDS.has(kindNorm)
          ? sOpt(repoCfg.fixRunner) ?? sOpt(repoCfg.fix_runner)
          : sOpt(repoCfg.buildRunner) ?? sOpt(repoCfg.build_runner)
      if (perKind) return perKind
      const repoRunner = sOpt(repoCfg.runner)
      if (repoRunner) return repoRunner
    }
  }

  if (isRecord(models)) {
    const listKey = modelListForKind(kindNorm)
    const lists = [listKey, ...(["build", "fix", "review", "panel"] as const).filter((k) => k !== listKey)]

    if (isRecord(opts?.selection)) {
      const wantInst = sOpt(opts.selection.instanceId)
      const wantModel = sOpt(opts.selection.model)
      if (wantInst && wantModel) {
        for (const ln of lists) {
          const entries = models[ln]
          if (!Array.isArray(entries)) continue
          for (const entry of entries) {
            if (!isRecord(entry) || !isRecord(entry.selection)) continue
            if (entry.selection.instanceId === wantInst && entry.selection.model === wantModel) {
              const r = sOpt(entry.runner)
              if (r) return r
            }
          }
        }
      }
    }

    const primaryList = models[listKey]
    if (Array.isArray(primaryList)) {
      for (const entry of primaryList) {
        if (!isRecord(entry) || entry.enabled === false) continue
        const r = sOpt(entry.runner)
        if (r) return r
      }
    } else if (isRecord(primaryList)) {
      const r = sOpt(primaryList.runner)
      if (r) return r
    }

    const topModelRunner = sOpt(models.runner) ?? sOpt(models.default_runner) ?? sOpt(models.defaultRunner)
    if (topModelRunner) return topModelRunner
  }

  if (isRecord(config)) {
    const topCfgRunner = sOpt(config.runner) ?? sOpt(config.defaultRunner) ?? sOpt(config.default_runner)
    if (topCfgRunner) return topCfgRunner
  }

  return "t3"
}

async function runGit(worktree: string, args: ReadonlyArray<string>): Promise<{ readonly code: number; readonly stdout: string; readonly stderr: string }> {
  const proc = Bun.spawn(["git", "-C", worktree, ...args], {
    stdout: "pipe",
    stderr: "pipe"
  })
  const [stdout, stderr, code] = await Promise.all([
    new Response(proc.stdout).text(),
    new Response(proc.stderr).text(),
    proc.exited
  ])
  return { code, stdout: stdout.trim(), stderr: stderr.trim() }
}

const matchesAllowedPath = (filePath: string, allowedPaths: ReadonlyArray<string>): boolean => {
  const cleanFile = filePath.replace(/^\.\//, "")
  for (const rawPat of allowedPaths) {
    const pat = rawPat.trim().replace(/^\.\//, "").replace(/\/\*\*$/, "").replace(/\/\*$/, "").replace(/\/+$/, "")
    if (!pat) continue
    if (cleanFile === pat || cleanFile.startsWith(`${pat}/`)) return true
  }
  return false
}

export async function verifyWorktreeDelivery(opts: VerifyWorktreeDeliveryOptions): Promise<WorktreeDeliveryResult> {
  const worktree = path.resolve(opts.worktree)
  const baseRef = sOpt(opts.baseRef) ?? ""
  const reasons: Array<string> = []
  const dirtyFiles: Array<string> = []
  const changedFiles: Array<string> = []
  const disallowedFiles: Array<string> = []

  if (!existsSync(worktree) || !statSync(worktree).isDirectory()) {
    return {
      ok: false,
      worktree,
      baseRef,
      head: null,
      aheadCommits: 0,
      clean: false,
      dirtyFiles,
      changedFiles,
      disallowedFiles,
      reasons: ["invalid_worktree"]
    }
  }

  if (!baseRef || baseRef.startsWith("-") || !SAFE_REF_RE.test(baseRef)) {
    return {
      ok: false,
      worktree,
      baseRef,
      head: null,
      aheadCommits: 0,
      clean: false,
      dirtyFiles,
      changedFiles,
      disallowedFiles,
      reasons: ["invalid_base_ref"]
    }
  }

  const insideRes = await runGit(worktree, ["rev-parse", "--is-inside-work-tree"])
  if (insideRes.code !== 0 || insideRes.stdout !== "true") {
    return {
      ok: false,
      worktree,
      baseRef,
      head: null,
      aheadCommits: 0,
      clean: false,
      dirtyFiles,
      changedFiles,
      disallowedFiles,
      reasons: ["not_a_git_worktree"]
    }
  }

  const headRes = await runGit(worktree, ["rev-parse", "--verify", "HEAD"])
  const head = headRes.code === 0 && HEAD_RE.test(headRes.stdout) ? headRes.stdout : null
  if (!head) reasons.push("missing_head")

  const statusRes = await runGit(worktree, ["status", "--porcelain"])
  if (statusRes.code !== 0) {
    reasons.push("git_status_failed")
  } else if (statusRes.stdout.length > 0) {
    for (const line of statusRes.stdout.split(/\r?\n/)) {
      const trimmed = line.trimEnd()
      if (!trimmed) continue
      const entry = trimmed.length > 3 ? trimmed.slice(3).trim() : trimmed
      const arrowIdx = entry.indexOf(" -> ")
      dirtyFiles.push(arrowIdx >= 0 ? entry.slice(arrowIdx + 4) : entry)
    }
  }
  const clean = dirtyFiles.length === 0
  if (!clean) reasons.push("dirty_worktree")

  let aheadCommits = 0
  const aheadRes = await runGit(worktree, ["rev-list", "--count", `${baseRef}..HEAD`])
  if (aheadRes.code !== 0) {
    reasons.push("invalid_base_ref")
  } else {
    const n = Number.parseInt(aheadRes.stdout, 10)
    aheadCommits = Number.isInteger(n) && n >= 0 ? n : 0
    if (aheadCommits <= 0) reasons.push("no_commits_ahead")
  }

  if (aheadRes.code === 0) {
    let diffRes = await runGit(worktree, ["diff", "--name-only", `${baseRef}...HEAD`])
    if (diffRes.code !== 0) {
      diffRes = await runGit(worktree, ["diff", "--name-only", `${baseRef}..HEAD`])
    }
    if (diffRes.code !== 0) {
      reasons.push("git_diff_failed")
    } else if (diffRes.stdout.length > 0) {
      for (const file of diffRes.stdout.split(/\r?\n/)) {
        const f = file.trim()
        if (f) changedFiles.push(f)
      }
    }
  }

  const forbidden = changedFiles.filter((f) => FORBIDDEN_WORKFLOW_RE.test(f))
  if (forbidden.length > 0) {
    reasons.push("forbidden_ci_workflow")
    for (const f of forbidden) disallowedFiles.push(f)
  }

  if (opts.allowedPaths && opts.allowedPaths.length > 0) {
    for (const f of changedFiles) {
      if (!matchesAllowedPath(f, opts.allowedPaths) && !disallowedFiles.includes(f)) {
        disallowedFiles.push(f)
      }
    }
    if (disallowedFiles.length > 0 && !reasons.includes("disallowed_paths")) {
      reasons.push("disallowed_paths")
    }
  }

  return {
    ok: reasons.length === 0,
    worktree,
    baseRef,
    head,
    aheadCommits,
    clean,
    dirtyFiles,
    changedFiles,
    disallowedFiles,
    reasons
  }
}

export const isValidRepoSlug = (repo: unknown): repo is string => typeof repo === "string" && REPO_RE.test(repo)
