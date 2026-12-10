import { existsSync, statSync } from "node:fs"
import path from "node:path"
import { EVENT_KINDS, JOURNAL_SCHEMA_VERSION } from "./events.generated"
import { asPosInt, execCmd, HEAD_RE, normRow, REPO_RE, sOpt } from "./util"

export interface PrSnapshot {
  readonly repo: string; readonly pr: number; readonly head: string; readonly state: string
  readonly merged?: boolean; readonly labels?: ReadonlyArray<string>; readonly commitCount?: number
}
export interface GateTamperOptions { readonly gateAttempt?: string; readonly ticket?: number | null; readonly now?: number }
export interface GateTamperResult {
  readonly tampered: boolean; readonly verdictVoid: boolean; readonly reasons: Array<string>; readonly events: Array<Record<string, unknown>>
}
export interface VerifyWorktreeDeliveryOptions { readonly worktree: string; readonly baseRef: string; readonly allowedPaths?: ReadonlyArray<string> }
export interface WorktreeDeliveryResult {
  readonly ok: boolean; readonly worktree: string; readonly baseRef: string; readonly head: string | null
  readonly aheadCommits: number; readonly clean: boolean; readonly dirtyFiles: Array<string>
  readonly changedFiles: Array<string>; readonly disallowedFiles: Array<string>; readonly reasons: Array<string>
}

const GATE_TAMPERED_EVENT = "gate_tampered" as const
const SAFE_REF_RE = /^[A-Za-z0-9._/@^{}~-]+$/
const FORBIDDEN_WORKFLOW_RE = /^(?:\.github\/workflows\/|\.woodpecker(?:\/|$)|\.woodpecker\.ya?ml$)/
if (!EVENT_KINDS.includes(GATE_TAMPERED_EVENT)) throw new Error(`Missing ${GATE_TAMPERED_EVENT} in EVENT_KINDS`)

const normLabels = (labels?: ReadonlyArray<string>): Set<string> => new Set((labels ?? []).map((l) => l.trim()).filter(Boolean))

export function checkGateTamper(before: PrSnapshot, after: PrSnapshot, opts?: GateTamperOptions): GateTamperResult {
  const reasons: Array<string> = []
  if (before.repo !== after.repo) reasons.push("repo_mismatch")
  if (before.pr !== after.pr) reasons.push("pr_mismatch")
  if (after.head !== before.head) reasons.push("head_changed")
  if (after.state !== before.state) reasons.push("state_changed")
  if (after.merged === true) reasons.push("pr_merged")

  const bLbl = normLabels(before.labels), aLbl = normLabels(after.labels)
  const labelsAdded = Array.from(aLbl).filter((l) => !bLbl.has(l)).sort()
  const labelsRemoved = Array.from(bLbl).filter((l) => !aLbl.has(l)).sort()
  if (labelsAdded.length > 0 || labelsRemoved.length > 0) reasons.push("labels_mutated")
  if (typeof before.commitCount === "number" && typeof after.commitCount === "number" && before.commitCount !== after.commitCount) {
    reasons.push("commit_count_changed")
  }
  if (reasons.length === 0) return { tampered: false, verdictVoid: false, reasons: [], events: [] }

  const event = normRow({
    v: JOURNAL_SCHEMA_VERSION, event: GATE_TAMPERED_EVENT, actor: "tamper", repo: before.repo,
    ticket: opts?.ticket ?? null, pr: asPosInt(before.pr), head: after.head, attempt: opts?.gateAttempt ?? null, kind: "gate",
    data: {
      before_head: before.head, after_head: after.head, before_state: before.state, after_state: after.state,
      merged: Boolean(after.merged), reasons, verdict_void: true, re_gate: true, labels_added: labelsAdded, labels_removed: labelsRemoved,
      ...(typeof before.commitCount === "number" ? { before_commit_count: before.commitCount } : {}),
      ...(typeof after.commitCount === "number" ? { after_commit_count: after.commitCount } : {})
    }
  }, opts?.now ?? Date.now() / 1000, "tamper")
  return { tampered: true, verdictVoid: true, reasons, events: [event] }
}

async function runGit(worktree: string, args: ReadonlyArray<string>) {
  const r = await execCmd(["git", "-C", worktree, ...args])
  // Preserve leading status space on line 1 (e.g. " M foo.txt").
  return { code: r.code, stdout: r.stdout.replace(/\r?\n$/, ""), stderr: r.stderr.trim() }
}

const matchesAllowedPath = (filePath: string, allowedPaths: ReadonlyArray<string>): boolean => {
  const clean = filePath.replace(/^\.\//, "")
  return allowedPaths.some((raw) => {
    const pat = raw.trim().replace(/^\.\//, "").replace(/\/\*\*$/, "").replace(/\/\*$/, "").replace(/\/+$/, "")
    return Boolean(pat) && (clean === pat || clean.startsWith(`${pat}/`))
  })
}

export async function verifyWorktreeDelivery(opts: VerifyWorktreeDeliveryOptions): Promise<WorktreeDeliveryResult> {
  const worktree = path.resolve(opts.worktree), baseRef = sOpt(opts.baseRef) ?? ""
  const reasons: Array<string> = [], dirtyFiles: Array<string> = [], changedFiles: Array<string> = [], disallowedFiles: Array<string> = []
  const failEarly = (reason: string): WorktreeDeliveryResult => ({
    ok: false, worktree, baseRef, head: null, aheadCommits: 0, clean: false,
    dirtyFiles, changedFiles, disallowedFiles, reasons: [reason]
  })

  if (!existsSync(worktree) || !statSync(worktree).isDirectory()) return failEarly("invalid_worktree")
  if (!baseRef || baseRef.startsWith("-") || !SAFE_REF_RE.test(baseRef)) return failEarly("invalid_base_ref")

  const insideRes = await runGit(worktree, ["rev-parse", "--is-inside-work-tree"])
  if (insideRes.code !== 0 || insideRes.stdout.trim() !== "true") return failEarly("not_a_git_worktree")

  const [headRes, statusRes, aheadRes, diffRes0] = await Promise.all([
    runGit(worktree, ["rev-parse", "--verify", "HEAD"]),
    runGit(worktree, ["status", "--porcelain"]),
    runGit(worktree, ["rev-list", "--count", `${baseRef}..HEAD`]),
    runGit(worktree, ["diff", "--name-only", `${baseRef}...HEAD`])
  ])

  const headTrim = headRes.stdout.trim()
  const head = headRes.code === 0 && HEAD_RE.test(headTrim) ? headTrim : null
  if (!head) reasons.push("missing_head")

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
  if (aheadRes.code !== 0) {
    reasons.push("invalid_base_ref")
  } else {
    const n = Number.parseInt(aheadRes.stdout.trim(), 10)
    aheadCommits = Number.isInteger(n) && n >= 0 ? n : 0
    if (aheadCommits <= 0) reasons.push("no_commits_ahead")
    const diffRes = diffRes0.code === 0 ? diffRes0 : await runGit(worktree, ["diff", "--name-only", `${baseRef}..HEAD`])
    if (diffRes.code !== 0) reasons.push("git_diff_failed")
    else if (diffRes.stdout.length > 0) {
      for (const file of diffRes.stdout.split(/\r?\n/)) {
        const f = file.trim()
        if (f) changedFiles.push(f)
      }
    }
  }

  for (const f of changedFiles) {
    if (FORBIDDEN_WORKFLOW_RE.test(f)) {
      if (!reasons.includes("forbidden_ci_workflow")) reasons.push("forbidden_ci_workflow")
      disallowedFiles.push(f)
    } else if (opts.allowedPaths && opts.allowedPaths.length > 0 && !matchesAllowedPath(f, opts.allowedPaths)) {
      disallowedFiles.push(f)
      if (!reasons.includes("disallowed_paths")) reasons.push("disallowed_paths")
    }
  }

  return { ok: reasons.length === 0, worktree, baseRef, head, aheadCommits, clean, dirtyFiles, changedFiles, disallowedFiles, reasons }
}

export const isValidRepoSlug = (repo: unknown): repo is string => typeof repo === "string" && REPO_RE.test(repo)
