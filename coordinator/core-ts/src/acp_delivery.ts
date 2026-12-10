import { randomBytes } from "node:crypto"
import { existsSync, statSync } from "node:fs"
import { mkdir, readFile, rm, writeFile } from "node:fs/promises"
import os from "node:os"
import path from "node:path"
import type { AcpJob } from "./acp"
import type { JournalEvent } from "./events.generated"
import * as gate from "./gate"
import { buildBundleInCommand, buildBundleOutCommand, buildPruneWorktreeCommand, DEFAULT_WORKTREE_ROOT, DEFAULT_WRAPPER_PATH, validateWorktreePath } from "./sandbox"
import { renderSkillsPromptBlock } from "./skills"
import { verifyWorktreeDelivery, type VerifyWorktreeDeliveryOptions, type WorktreeDeliveryResult } from "./tamper"
import { asPosInt, execCmd, execCmdBytes, expandHome, isGateKind, isRecord, normRow, REPO_RE, sha256Hex, sOpt, type UnknownRecord } from "./util"

const SAFE_BRANCH_RE = /^[A-Za-z0-9._/-]+$/
const PR_URL_NUM_RE = /\/pull\/([1-9][0-9]*)\b/

export interface CmdResult { readonly rc: number; readonly stdout: string; readonly stderr: string }
export interface CmdBytesResult { readonly rc: number; readonly stdout: Uint8Array; readonly stderr: string }
export interface AcpDeliveryDeps {
  readonly runCmd?: (argv: ReadonlyArray<string>, opts?: { readonly cwd?: string; readonly stdinBytes?: Uint8Array }) => Promise<CmdResult>
  readonly runCmdBytes?: (argv: ReadonlyArray<string>, opts?: { readonly cwd?: string; readonly stdinBytes?: Uint8Array }) => Promise<CmdBytesResult>
  readonly verifyDelivery?: (opts: VerifyWorktreeDeliveryOptions) => Promise<WorktreeDeliveryResult>
  readonly wrapperPath?: string; readonly worktreesRoot?: string; readonly home?: string; readonly tmpDir?: string
}
export interface PreparedAcpWorktree {
  readonly worktree: string; readonly checkout: string; readonly baseSha: string
  readonly baseBranch: string; readonly targetBranch: string; readonly isGate: boolean; readonly promptSuffix: string
}
export interface AcpDeliveryMeta {
  readonly sessionId: string; readonly runner: string; readonly attempt: string | null; readonly kind: string | null
  readonly repo: string | null; readonly ticket: number | null; readonly pr: number | null; readonly head: string | null
  readonly model: string | null; readonly title: string | null; readonly worktree: string; readonly checkout: string
  readonly baseSha: string; readonly baseBranch: string; readonly targetBranch: string
  readonly allowedPaths?: ReadonlyArray<string> | null; readonly uiVisual?: boolean; readonly isGate: boolean
}
export interface AcpDeliveryResult { readonly event: JournalEvent; readonly extraEvents: Array<JournalEvent> }

const defaultRunCmdBytes = async (argv: ReadonlyArray<string>, opts?: { readonly cwd?: string; readonly stdinBytes?: Uint8Array }): Promise<CmdBytesResult> => {
  const r = await execCmdBytes(argv, { cwd: opts?.cwd, stdin: opts?.stdinBytes })
  return { rc: r.code, stdout: r.stdout, stderr: r.stderr }
}
const defaultRunCmd = async (argv: ReadonlyArray<string>, opts?: { readonly cwd?: string; readonly stdinBytes?: Uint8Array }): Promise<CmdResult> => {
  const r = await execCmd(argv, { cwd: opts?.cwd, stdin: opts?.stdinBytes })
  return { rc: r.code, stdout: r.stdout, stderr: r.stderr }
}

const sanitizeBranch = (raw: string, fallback: string): string => {
  const c = raw.trim().replace(/^refs\/heads\//, "")
  return c && !c.startsWith("-") && !c.startsWith("/") && !c.endsWith("/") && !c.includes("..") && !c.includes("//") && SAFE_BRANCH_RE.test(c) ? c : fallback
}

/** Resolve local git checkout path for a `owner/repo` pair. */
export function resolveRepoCheckout(repo: string, explicitCheckout?: string | null, home: string = os.homedir()): string {
  const explicit = sOpt(explicitCheckout)
  let resolved: string
  if (explicit) resolved = path.resolve(expandHome(explicit, home))
  else {
    if (!REPO_RE.test(repo)) throw new Error(`Invalid repository name: ${repo}`)
    resolved = path.join(home, "Code", repo.split("/")[1]!)
  }
  if (!existsSync(resolved) || !statSync(resolved).isDirectory() || !existsSync(path.join(resolved, ".git"))) {
    throw new Error(`Missing local git checkout for ${repo}: ${resolved}`)
  }
  return resolved
}

/** Produce a deterministic single-segment worktree directory slug from an attempt identifier. */
export function sanitizeAttemptSlug(attempt: string): string {
  const trimmed = attempt.trim() || "acp-job"
  const prefix = trimmed.replace(/[^A-Za-z0-9._-]+/g, "-").replace(/^-+|-+$/g, "").slice(0, 48) || "acp"
  return `${prefix}-${sha256Hex(trimmed).slice(0, 8)}`
}

const buildPromptSuffix = (isGate: boolean, startSha: string, uiVisual: boolean): string =>
  isGate
    ? `\n\nSandbox gate instructions: this checkout is read-only (no git/gh). End your reply with CHECK: PASS/FAIL ${startSha}, PROVIDES: PASS/FAIL ${startSha}${uiVisual ? `, UI_VISUAL: PASS/FAIL ${startSha}` : ""}, a \`\`\`json verdict/findings block, and final line VERDICT: PASS or VERDICT: FAIL.`
    : "\n\nSandbox delivery instructions: commit all changes locally on the checked-out branch with a clean working tree. Do NOT push or run gh; the coordinator verifies, pushes, and opens/updates the PR after you finish."

/** Prepare an isolated `uid=502` worktree via git bundle-in without mutating the host checkout's HEAD. */
export async function prepareAcpWorktree(job: AcpJob, deps?: AcpDeliveryDeps): Promise<PreparedAcpWorktree> {
  const repo = sOpt(job.repo)
  if (!repo) throw new Error("ACP job requires repo to prepare isolated worktree")
  const home = deps?.home ?? os.homedir(), tmpDir = deps?.tmpDir ?? os.tmpdir()
  const worktreesRoot = deps?.worktreesRoot ?? DEFAULT_WORKTREE_ROOT, wrapperPath = deps?.wrapperPath ?? DEFAULT_WRAPPER_PATH
  const runCmd = deps?.runCmd ?? defaultRunCmd

  const checkout = resolveRepoCheckout(repo, sOpt(job.checkout), home)
  const slug = sanitizeAttemptSlug(job.attempt || `acp-${Date.now()}`)
  const worktree = validateWorktreePath(path.join(worktreesRoot, slug), worktreesRoot)
  const kind = (sOpt(job.kind) ?? "build").toLowerCase(), taskType = (sOpt(job.taskType ?? job.task_type) ?? "").toLowerCase()
  const isGate = isGateKind(kind, taskType)

  const hasOrigin = (await runCmd(["git", "-C", checkout, "remote", "get-url", "origin"])).stdout.trim().length > 0
  if (hasOrigin) {
    const fetchRes = await runCmd(["git", "-C", checkout, "fetch", "--prune", "origin"])
    if (fetchRes.rc !== 0) throw new Error(`git fetch origin failed in ${checkout}: ${fetchRes.stderr.trim() || `exit ${fetchRes.rc}`}`)
    if ((isGate || kind === "fix") && job.pr && Number.isInteger(job.pr) && job.pr > 0) {
      await runCmd(["git", "-C", checkout, "fetch", "origin", `pull/${job.pr}/head`])
    }
  }

  const baseBranch = sanitizeBranch((sOpt(job.base) ?? "main").replace(/^origin\//, ""), "main")
  const fallbackTarget = job.pr && Number.isInteger(job.pr) && job.pr > 0 ? `acp/pr-${job.pr}` : `acp/${slug}`
  const targetBranch = sanitizeBranch(sOpt(job.branch) ?? fallbackTarget, fallbackTarget)

  const candidates = isGate || kind === "fix"
    ? [...(sOpt(job.head) ? [sOpt(job.head)!] : []), ...(job.pr ? ["FETCH_HEAD"] : []), ...(hasOrigin ? [`origin/${targetBranch}`, `origin/${baseBranch}`] : []), baseBranch, "HEAD"]
    : [...(hasOrigin ? [`origin/${baseBranch}`] : []), baseBranch, "HEAD"]

  let startSha: string | null = null
  for (const ref of candidates) {
    const r = await runCmd(["git", "-C", checkout, "rev-parse", "--verify", "--quiet", `${ref}^{commit}`])
    if (r.rc === 0) { startSha = r.stdout.trim(); break }
  }
  if (!startSha) throw new Error(`Unable to resolve base commit for ${repo} (candidates=${candidates.join(",")})`)

  const nonce = randomBytes(6).toString("hex"), ephBranch = `coord-in-${nonce}`, ephRef = `refs/heads/${ephBranch}`
  const bundlePath = path.join(tmpDir, `coord-in-${nonce}.bundle`), cpBundle = sOpt(job.checkpointBundlePath)

  if (cpBundle) {
    const resolvedCp = path.resolve(expandHome(cpBundle, home))
    if (!existsSync(resolvedCp) || !statSync(resolvedCp).isFile()) throw new Error(`Checkpoint bundle missing or unreadable: ${resolvedCp}`)
    let fetchCp = await runCmd(["git", "-C", checkout, "fetch", resolvedCp, `HEAD:${ephRef}`])
    if (fetchCp.rc !== 0) {
      const heads = await runCmd(["git", "-C", checkout, "bundle", "list-heads", resolvedCp])
      const firstRef = heads.rc === 0 ? sOpt(heads.stdout.trim().split(/\s+/)[1]) : null
      if (firstRef) fetchCp = await runCmd(["git", "-C", checkout, "fetch", resolvedCp, `${firstRef}:${ephRef}`])
    }
    if (fetchCp.rc !== 0) throw new Error(`Failed loading checkpoint bundle ${resolvedCp}: ${fetchCp.stderr.trim() || `exit ${fetchCp.rc}`}`)
  } else {
    const updRes = await runCmd(["git", "-C", checkout, "update-ref", ephRef, startSha])
    if (updRes.rc !== 0) throw new Error(`Failed creating ephemeral bundle ref ${ephRef}: ${updRes.stderr.trim() || `exit ${updRes.rc}`}`)
  }

  try {
    const bundleRes = await runCmd(["git", "-C", checkout, "bundle", "create", bundlePath, ephRef])
    if (bundleRes.rc !== 0) throw new Error(`git bundle create failed for ${ephRef}: ${bundleRes.stderr.trim() || `exit ${bundleRes.rc}`}`)
    const inRes = await runCmd(buildBundleInCommand({ worktree, branch: ephBranch, wrapperPath }), { cwd: "/", stdinBytes: await readFile(bundlePath) })
    if (inRes.rc !== 0) throw new Error(`bundle-in failed (${inRes.rc}): ${inRes.stderr.trim() || inRes.stdout.trim()}`)
  } finally {
    await runCmd(["git", "-C", checkout, "update-ref", "-d", ephRef]).catch(() => {})
    await rm(bundlePath, { force: true }).catch(() => {})
  }

  const skillBlock = renderSkillsPromptBlock({ repoRoot: checkout, role: isGate ? "gate" : taskType || kind, sandboxOnly: true, relativeToRoot: true, maxBytes: 2048 })
  const baseSuffix = buildPromptSuffix(isGate, startSha, Boolean(job.uiVisual))
  return { worktree, checkout, baseSha: startSha, baseBranch, targetBranch, isGate, promptSuffix: skillBlock.included.length > 0 ? `${baseSuffix}\n\n${skillBlock.text}` : baseSuffix }
}

const failEnded = (endedEvent: JournalEvent, reason: string): JournalEvent => {
  const baseData = isRecord(endedEvent.data) ? { ...endedEvent.data } : {}
  const ts = typeof endedEvent.ts === "number" && Number.isFinite(endedEvent.ts) ? endedEvent.ts : Date.now() / 1000
  return normRow({ ...endedEvent, data: { ...baseData, outcome: "failed", reason } }, ts, "acp-supervisor") as unknown as JournalEvent
}

const mkSupEvent = (meta: AcpDeliveryMeta, event: string, data: UnknownRecord, ts: number, over?: { readonly repo?: string | null; readonly pr?: number | null; readonly head?: string | null; readonly kind?: string | null }): JournalEvent =>
  normRow({
    event, actor: "acp-supervisor", repo: over?.repo ?? meta.repo, pr: over?.pr !== undefined ? over.pr : meta.pr,
    head: over?.head ?? meta.head, ticket: meta.ticket, attempt: meta.attempt, kind: over?.kind ?? meta.kind,
    thread: meta.sessionId, model: meta.model, data
  }, ts, "acp-supervisor") as unknown as JournalEvent

/** Verify/push/PR-create for builder/fixer runs or emit `gate_verdict` for gate runs after ACP session end. */
export async function deliverAcpWorktree(meta: AcpDeliveryMeta, endedEvent: JournalEvent, deps?: AcpDeliveryDeps): Promise<AcpDeliveryResult> {
  const data = isRecord(endedEvent.data) ? endedEvent.data : {}, outcome = typeof data.outcome === "string" ? data.outcome : ""
  if (outcome !== "finished" && outcome !== "completed") return { event: endedEvent, extraEvents: [] }
  const now = Date.now() / 1000

  if (meta.isGate) {
    const targetHead = meta.head ?? meta.baseSha, finalText = typeof data.final === "string" ? data.final : ""
    const parsed = gate.parseReply(finalText, targetHead, { uiVisual: Boolean(meta.uiVisual) })
    const ev = parsed === "PASS" || parsed === "FAIL"
      ? mkSupEvent(meta, "gate_verdict", { verdict: parsed, reply: finalText, base: meta.baseBranch, runner: meta.runner }, now, { head: targetHead, kind: "gate" })
      : mkSupEvent(meta, "verdict_block_missing", { reason: parsed === "CONFLICT" ? "verdict_conflict" : "missing_verdict_block", runner: meta.runner }, now, { head: targetHead, kind: "gate" })
    return { event: endedEvent, extraEvents: [ev] }
  }

  const runCmd = deps?.runCmd ?? defaultRunCmd, runCmdBytes = deps?.runCmdBytes ?? defaultRunCmdBytes
  const verifyDelivery = deps?.verifyDelivery ?? verifyWorktreeDelivery, wrapperPath = deps?.wrapperPath ?? DEFAULT_WRAPPER_PATH, tmpDir = deps?.tmpDir ?? os.tmpdir()

  const outRes = await runCmdBytes(buildBundleOutCommand({ worktree: meta.worktree, base: meta.baseSha, wrapperPath }), { cwd: "/" })
  if (outRes.rc !== 0 || outRes.stdout.byteLength === 0) {
    return { event: failEnded(endedEvent, outRes.stderr.toLowerCase().includes("empty bundle") ? "no_commits_produced" : `bundle_out_failed:${outRes.stderr.trim().slice(0, 200) || `exit_${outRes.rc}`}`), extraEvents: [] }
  }

  const nonce = randomBytes(6).toString("hex"), bundlePath = path.join(tmpDir, `coord-out-${nonce}.bundle`), stagingDir = path.join(tmpDir, `coord-stage-${nonce}`), outBranch = `coord-out-${nonce}`
  await writeFile(bundlePath, outRes.stdout)
  await mkdir(stagingDir, { recursive: true })

  const wtAdd = await runCmd(["git", "-C", meta.checkout, "worktree", "add", "--detach", stagingDir, meta.baseSha])
  if (wtAdd.rc !== 0) {
    await rm(bundlePath, { force: true }).catch(() => {}); await rm(stagingDir, { recursive: true, force: true }).catch(() => {})
    return { event: failEnded(endedEvent, `staging_worktree_failed:${wtAdd.stderr.trim().slice(0, 200)}`), extraEvents: [] }
  }

  try {
    const fetchRes = await runCmd(["git", "-C", stagingDir, "fetch", bundlePath, `HEAD:refs/heads/${outBranch}`])
    if (fetchRes.rc !== 0) return { event: failEnded(endedEvent, `bundle_fetch_failed:${fetchRes.stderr.trim().slice(0, 200)}`), extraEvents: [] }
    const coRes = await runCmd(["git", "-C", stagingDir, "checkout", outBranch])
    if (coRes.rc !== 0) return { event: failEnded(endedEvent, `bundle_checkout_failed:${coRes.stderr.trim().slice(0, 200)}`), extraEvents: [] }

    const delivery = await verifyDelivery({ worktree: stagingDir, baseRef: meta.baseSha, allowedPaths: meta.allowedPaths && meta.allowedPaths.length > 0 ? [...meta.allowedPaths] : undefined })
    if (!delivery.ok) return { event: failEnded(endedEvent, `delivery_rejected:${delivery.reasons.join(",") || "unknown"}`), extraEvents: [] }

    const headRes = await runCmd(["git", "-C", stagingDir, "rev-parse", "HEAD"])
    const newHead = headRes.rc === 0 ? headRes.stdout.trim() : delivery.head
    if (!newHead) return { event: failEnded(endedEvent, "missing_delivered_head"), extraEvents: [] }

    const kind = (sOpt(meta.kind) ?? "build").toLowerCase()
    const pushArgs = kind === "fix" ? ["git", "-C", stagingDir, "push", "origin", `HEAD:refs/heads/${meta.targetBranch}`] : ["git", "-C", stagingDir, "push", "-u", "origin", `HEAD:refs/heads/${meta.targetBranch}`]
    const pushRes = await runCmd(pushArgs)
    if (pushRes.rc !== 0) return { event: failEnded(endedEvent, `push_failed:${pushRes.stderr.trim().slice(0, 200) || `exit_${pushRes.rc}`}`), extraEvents: [] }

    const updatedEnded = normRow({ ...endedEvent, head: newHead, data: { ...data, head: newHead } }, typeof endedEvent.ts === "number" && Number.isFinite(endedEvent.ts) ? endedEvent.ts : now, "acp-supervisor") as unknown as JournalEvent
    if (kind === "fix") {
      return { event: updatedEnded, extraEvents: [mkSupEvent(meta, "pr_updated", { base: meta.baseBranch, branch: meta.targetBranch, runner: meta.runner }, now, { head: newHead })] }
    }

    const repo = sOpt(meta.repo)
    if (!repo) return { event: failEnded(endedEvent, "missing_repo_for_pr_create"), extraEvents: [] }
    const bodyLines = [...(meta.ticket ? [`Closes #${meta.ticket}`, ""] : []), `Automated ACP build via \`${meta.runner}\` at \`${newHead}\`.`, `Builder check: PASS ${newHead}`]
    const ghRes = await runCmd(["gh", "pr", "create", "-R", repo, "--base", meta.baseBranch, "--head", meta.targetBranch, "--title", sOpt(meta.title) ?? meta.targetBranch, "--body", bodyLines.join("\n")])
    if (ghRes.rc !== 0) return { event: failEnded(endedEvent, `pr_create_failed:${ghRes.stderr.trim().slice(0, 200) || `exit_${ghRes.rc}`}`), extraEvents: [] }
    const prUrl = ghRes.stdout.trim(), m = PR_URL_NUM_RE.exec(prUrl), createdPr = (m?.[1] ? asPosInt(Number.parseInt(m[1], 10)) : null) ?? meta.pr
    return {
      event: updatedEnded,
      extraEvents: [mkSupEvent(meta, "pr_opened", { base: meta.baseBranch, branch: meta.targetBranch, ...(prUrl ? { url: prUrl } : {}), runner: meta.runner }, now, { repo, pr: createdPr, head: newHead })]
    }
  } finally {
    await runCmd(["git", "-C", meta.checkout, "worktree", "remove", "--force", stagingDir]).catch(() => {})
    await rm(stagingDir, { recursive: true, force: true }).catch(() => {})
    await runCmd(["git", "-C", meta.checkout, "branch", "-D", outBranch]).catch(() => {})
    await rm(bundlePath, { force: true }).catch(() => {})
  }
}

/** Prune a finished `uid=502` ACP worktree through the isolated wrapper without failing delivery. */
export async function cleanupAcpWorktree(worktree: string, deps?: AcpDeliveryDeps): Promise<boolean> {
  try {
    const validated = validateWorktreePath(worktree, deps?.worktreesRoot ?? DEFAULT_WORKTREE_ROOT)
    const runCmd = deps?.runCmd ?? defaultRunCmd
    const res = await runCmd(buildPruneWorktreeCommand({ worktree: validated, wrapperPath: deps?.wrapperPath ?? DEFAULT_WRAPPER_PATH }), { cwd: "/" })
    return res.rc === 0
  } catch { return false }
}
