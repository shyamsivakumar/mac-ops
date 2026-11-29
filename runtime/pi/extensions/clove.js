// Flagged clove extension for Pi (opt-in via CLOVE_WORKTREES=1; default OFF).
const EXCLUDED = ["slash-eureka", "action-underwriting-hub", "ascend-mcp", "cairn", "strata"];
const HINT = "Clove worktrees enabled (CLOVE_WORKTREES=1): use clove_new or scripts/worktree_create.py instead of git worktree add.";

function flagOn() {
  return ["1", "true", "yes", "on"].includes((process.env.CLOVE_WORKTREES || "").trim().toLowerCase());
}

function excluded(cwd) {
  const lower = String(cwd || "").toLowerCase();
  return EXCLUDED.some((tok) => lower.includes(tok));
}

async function isEligible(pi, cwd) {
  if (!flagOn() || excluded(cwd)) return false;
  try {
    const remote = await pi.exec("git", ["config", "--get", "remote.origin.url"], { cwd, timeout: 3000 });
    if (excluded(remote.stdout)) return false;
    const res = await pi.exec("clove", ["hook", "check"], { cwd, timeout: 3000 });
    return res.code === 0 && res.stdout.trim().startsWith("{") && JSON.parse(res.stdout)?.managed === true;
  } catch { return false; }
}

async function cloveJson(pi, args, cwd, signal) {
  const res = await pi.exec("clove", args, { cwd, signal });
  const json = res.stdout.trim().startsWith("{") ? JSON.parse(res.stdout) : {};
  if (res.code !== 0) throw new Error(json.error || res.stderr.trim() || `clove exited (${res.code})`);
  return json;
}

const TOOLS = [
  { name: "clove_new", label: "clove new", description: "Create a clove clone in an initialized personal repo.",
    parameters: { type: "object", properties: { branch: { type: "string" }, base: { type: "string" } }, additionalProperties: false },
    args: ({ branch, base }) => ["new", "--json", ...(base ? ["--base", base] : []), ...(branch ? ["--", branch] : [])] },
  { name: "clove_list", label: "clove ls", description: "List clove clones for this repo.",
    parameters: { type: "object", properties: {}, additionalProperties: false }, args: () => ["ls", "--json"] },
  { name: "clove_remove", label: "clove rm", description: "Remove a clean clove clone you created.",
    parameters: { type: "object", properties: { name: { type: "string" } }, required: ["name"], additionalProperties: false },
    args: ({ name }) => ["rm", "--json", "--", name] },
];

export default function (pi) {
  let registered = false;
  pi.on("session_start", async (_event, ctx) => {
    if (registered || !(await isEligible(pi, ctx.cwd))) return;
    registered = true;
    for (const { args, ...tool } of TOOLS) {
      pi.registerTool({ ...tool, async execute(_id, params, signal, _onUpdate, ctx2) {
        if (!(await isEligible(pi, ctx2.cwd))) throw new Error("clove is not enabled for this repo (flag off, excluded, or not initialized)");
        const details = await cloveJson(pi, args(params ?? {}), ctx2.cwd, signal);
        return { content: [{ type: "text", text: JSON.stringify(details) }], details };
      } });
    }
  });
  pi.on("before_agent_start", async (event, ctx) => {
    if (!(await isEligible(pi, ctx.cwd))) return;
    if (typeof event.systemPrompt === "string" && !event.systemPrompt.includes(HINT)) {
      return { systemPrompt: `${event.systemPrompt}\n\n${HINT}` };
    }
  });
}
