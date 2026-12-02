// Coordinator guard + wake. Owned by the coordinator config (~/.pi/agent-coordinator).
// Deny-only: nobody watches the tab, so nothing here asks. A blocked call returns a
// reason; the coordinator routes the work to a T3 thread or parks it for Shyam.
// Changing this file needs Shyam's OK (the guard blocks the coordinator from editing it).
// @ts-nocheck
import os from "node:os";
import path from "node:path";
import fs from "node:fs";
import { execFile } from "node:child_process";

const HOME = os.homedir();
const COORD = path.join(HOME, "Code/coordinator");
const SELF = path.join(HOME, ".pi/agent-coordinator");

// ---------- paths ----------
const WRITE_OK = [
  COORD + "/",
  path.join(SELF, "skills") + "/",
  path.join(HOME, ".coordinator/queue") + "/",
  "/tmp/",
  "/private/tmp/",
  "/var/folders/",
  "/private/var/folders/",
];
const SECRET_PATH = /(^|[/\s'"=<>])(\.env(\.[\w-]+)?|auth\.json|\.netrc|\.npmrc|\.pypirc|id_[rd]sa\w*|[\w.-]*\.pem|credentials(\.json)?)(?=$|[\s'"/;|&)<>\\])|\.ssh\/|\.aws\/|\.t3\/(?:userdata\/)?settings\.json|\.config\/gh\/hosts\.yml/;

function abs(p: string, cwd: string) {
  if (!p) return p;
  if (p.startsWith("~")) p = HOME + p.slice(1);
  return path.resolve(cwd, p);
}

// ---------- bash rules ----------
const H = "(?:~|\\$HOME|\\$\\{HOME\\}|" + HOME.replace(/\//g, "\\/") + ")";
// Protected trees: every repo under ~/Code except coordinator, T3 worktrees, this guard.
const PROTECTED = new RegExp(
  H + "\\/(?:Code\\/(?!coordinator(?:\\/|\\b))[^\\s'\";|&)]+|\\.t3\\/worktrees|\\.pi\\/agent-coordinator\\/(?:extensions|settings\\.json|AGENTS\\.md|auth\\.json))",
);
const MUTATING = /(?:^|[^<0-9&])>>?(?!&)|\btee\b|\b(?:cp|mv|rm|rmdir|ln|touch|mkdir|install|rsync|truncate|patch|chmod|chown)\b|\bsed\s+(?:-\w*\s+)*-i|\bperl\s+-\w*i|\bgit\s+apply\b|\bwrite_text\b|open\([^)]*['"][wa]/;
const GIT_SUB = "\\bgit(?:\\s+(?:-C\\s+\\S+|-c\\s+\\S+|--[\\w-]+(?:=\\S+)?))*\\s+";

const GH_PR_RE = /\bgh\s+pr\s+(?:merge|close|ready|edit|review)\b/;
const DENY: Array<[RegExp, string]> = [
  [new RegExp(GIT_SUB + "(?:commit|push|merge|rebase|reset|revert|cherry-pick|am|clean|restore|switch|checkout|stash|tag|filter-branch|update-ref)\\b"), "git writes belong to T3 threads; send it to the task thread"],
  [new RegExp(GIT_SUB + "(?:branch\\s+-[dDmM]|worktree\\s+(?:remove|prune|move)|gc|prune)\\b"), "git deletions need Shyam's OK"],
  [/--no-verify|--admin\b|--force\b|\s-f\s+origin|\+refs\//, "no --no-verify, --admin or force flags"],
  [GH_PR_RE, "gates merge PRs themselves; the coordinator never does"],
  [/\bgh\s+(?:repo|release|secret|variable|workflow|ruleset)\s+(?:delete|create|edit|set|remove|archive|rename|run|enable|disable)\b/, "repo-level gh writes need Shyam"],
  [/\bgh\s+api\b(?=[^;&|]*(?:-X\s*(?:POST|PUT|PATCH|DELETE)|--method\s+(?:POST|PUT|PATCH|DELETE)|\s-[fF]\s|--(?:raw-)?field|--input))/i, "gh api is read-only here (use gh issue for ticket edits)"],
  [/(?:^|[\n;&|(`'"]\s*|\bnpx\s+|\bbunx\s+|\$\(\s*)(?:vercel|railway|wrangler|flyctl|fly|netlify|heroku|terraform|pulumi|alchemy)\b/, "deploys and infra go through T3 threads under an approval"],
  [/\brm\s+(?:-\w*[rR]|--recursive)|\bfind\b[^|;&]*\s-(?:delete|exec\s+rm)\b|\bsrm\b|\bshred\b|\bunlink\b|\brmdir\b|\bos\.(?:remove|unlink|rmdir)\b|\bshutil\.rmtree\b|\bfs\.(?:rm|unlink)/, "deletion needs Shyam's OK"],
  [/\btruncate\b|\bcp\s+\/dev\/null\b|:\s*>\s*\S/, "truncating files needs Shyam's OK"],
  [/\blaunchctl\s+(?:bootout|unload|remove|disable|kill)\b/, "stopping launchd jobs needs Shyam's OK"],
  [/\bemp-hub\b|\bemp\s+call\b/, "Empryo is gone; use coordq/t3mcp"],
  [/\bsecurity\s+(?:find|dump|export)-|\bprintenv\b|(?:^|[;&|]\s*)env\s*(?:$|[|;&])|\bset\s*\|/, "would print secrets"],
  [/\bsudo\b/, "no sudo"],
  [/\b(?:npm|pnpm|yarn|bun)\s+(?:i|install|add|publish)\b|\bpip3?\s+install\b|\bbrew\s+(?:install|uninstall|upgrade)\b/, "installs go through a T3 thread"],
];

// Plain rm only for files under temp dirs; anything else is a deletion and needs Shyam.
const TEMP = /^["']?(?:\/tmp\/|\/private\/tmp\/|\/var\/folders\/|\/private\/var\/folders\/|\$TMPDIR\/|\$\{TMPDIR\}\/)/;
function checkRm(cmd: string): string | undefined {
  for (const m of cmd.matchAll(/(?:^|[;&|(`]\s*|\bxargs\s+|\bsudo\s+)rm\s+([^;&|)`]*)/g)) {
    const args = m[1].trim().split(/\s+/).filter((a) => a && !a.startsWith("-"));
    if (!args.length || !args.every((a) => TEMP.test(a))) return "rm outside temp dirs is a deletion; it needs Shyam's OK (move it to $TMPDIR instead if it is scratch)";
  }
  if (/\bxargs\b[^|;&]*\brm\b/.test(cmd)) return "rm via xargs needs Shyam's OK";
  return undefined;
}
// Single > onto an existing coordinator doc wipes it; append with >> or use the edit tool.
function checkClobber(cmd: string): string | undefined {
  for (const m of cmd.matchAll(/(?:^|[^>0-9&])>\|?\s*["']?([^\s"';&|)]+)/g)) {
    let t = m[1];
    if (t.startsWith("/dev/") || TEMP.test(t)) continue;
    const a = abs(t, COORD);
    if (a.startsWith(COORD + "/") && fs.existsSync(a)) return `> would overwrite ${t}; use >> or the edit tool`;
  }
  return undefined;
}

// A lone coordq, t3mcp, or hc send call carries message payload text. Only two
// exact shapes are treated as payload: plain words plus single-quoted strings
// (bash expands nothing inside '...'), optionally ending in a quoted-delimiter
// heredoc whose first closing line is the last line. Anything else is checked in full.
const WORD = "(?:[A-Za-z0-9_./:=@,+%-]|'[^']*'|\\\\')+";
const BIN = "(?:" + H + "\\/\\.local\\/bin\\/)?";
const CALL = new RegExp("^\\s*" + BIN + "(coordq|t3mcp|hc[ \\t]+send)((?:[ \\t]+" + WORD + ")*)[ \\t]*");
const unqWord = (tok: string) => tok.replace(/'([^']*)'|\\'/g, (_, q) => (q !== undefined ? q : "'"));
function dispatchText(cmd: string): string {
  const m = cmd.match(new RegExp(CALL.source + "(?:<<[ \\t]*'(\\w+)'[ \\t]*)?(?:\\n([\\s\\S]*))?$"));
  if (!m) return cmd;
  const cmdName = m[1], argText = m[2], delim = m[3], rest = m[4];
  if (!delim ? rest !== undefined && !/^\n*$/.test(rest) : rest === undefined) return cmd;
  if (delim) {
    const bodyLines = rest.replace(/\n+$/, "").split("\n");
    if (bodyLines.findIndex((line) => line === delim) !== bodyLines.length - 1) return cmd;
  }
  const raw = argText.match(new RegExp(WORD, "g")) || [];
  const args = raw.map(unqWord);
  const isHc = cmdName.startsWith("hc");
  const out: string[] = [cmdName];
  for (let i = 0; i < args.length; i++) {
    const a = args[i], prev = i > 0 ? args[i - 1] : "";
    const msgEq = /^--(?:message|msg)=/.test(a);
    const isPayload =
      raw[i].includes("'") && (
        msgEq || prev === "--message" || prev === "-m" ||
        (a.trimStart().startsWith("{") && a.trimEnd().endsWith("}")) ||
        (isHc && i >= 1 && prev !== "-f" && !a.startsWith("-") && !a.startsWith("+refs/"))
      );
    out.push(isPayload ? (msgEq ? a.slice(0, a.indexOf("=") + 1) + "''" : "''") : a);
  }
  return out.join(" ");
}

// ---------- approved Decisions-board product-PR actions ----------
const NOT_A_REPO = /^(?:pr|prs|issue|issues|ticket|tickets|pull|pulls|merge|close|closed|open|edit|remove|label|approve|approved|yes|no|and|or|the|for|on|in|of|with|from|to|by|as|at|re|see|via|head|gate|pass|fail|card|item)$/i;
const PR_GROUP = /\b([A-Za-z0-9_.-]+(?:\/[A-Za-z0-9_.-]+)?)\s*(#\d+(?:(?:\s*,\s*|\s+and\s+|\s+)#\d+)*)/g;
const isMacOpsRepo = (r: string) => { const l = r.toLowerCase(); return l === "mac-ops" || l.endsWith("/mac-ops"); };
const CLOSE_ACT = /\b(?:close|closing|drop)\b/i, UNLABEL_ACT = /\b(?:merge|land|unlabel|remove(?:\s+the)?\s+(?:review\s+)?label|merge:shyam-review|shyam-review)\b/i;
const PURE_YES = /^(?:yes|approved|approve)(?:[\s,.!]*(?:close(?:\s+(?:it|them))?|merge(?:\s+(?:it|them))?|land(?:\s+(?:it|them))?|unlabel(?:\s+(?:it|them))?|remove(?:\s+the)?\s+label|proceed|go\s+ahead))?[.!]*$/i;
const NEGATE_CLS = /\b(?:no|not|don['’]?t|never|cancel|hold|holding|skip|stop|reject|revoke|avoid|prevent|without|keep|leave|wait|defer|pause|postpone|(?:stay|remain)\s+open)\b/i, HOLD_ANS = /\b(?:hold|holding|cancel|stop|revoke|keep|leave|wait|defer|pause|postpone|(?:stay|remain)\s+open)\b/i;
const COND_WORD = /\b(?:after|before|once|until|unless|when|while|if|pending|waiting\s+on|depends?\s+on|blocked\s+(?:by|on)|subject\s+to|provided|assuming|except)\b/i, CTX_PRE = /\b(?:instead\s+of|rather\s+than|via|replaced\s+by|superseded\s+by)\b/i, LIST_SEP = /^\s*(?:,|&|,?\s+and)\s*$/i;
const CLAUSE_SPLIT = /;|(?:,\s*|\s+[—-]\s+|\band\s+)(?=(?:(?:please|then)\s+)?(?:close|closing|merge|land|remove|unlabel|keep|leave|hold|don['’]?t|do\s+not)\b)/i;
const LEAD = "(?:(?:please|then|ok\\s+to|ready\\s+to|go\\s+ahead\\s+and|approve(?:\\s+to)?|can\\s+we|should\\s+we)\\s+)?", SAFE_AFTER = /^(?:\s*\((?:(?:superseded|replaced)\s+by\s+[^)]+|duplicate\s+of\s+[^)]+|[A-Z]+-\d+)\)|\s*,\s*(?:replacing|superseding)\s+\S+(?:\s*#\d+)?)?\s*[.!?]?\s*$/i;
const GRANT_CLOSE = new RegExp(`^\\s*${LEAD}(?:close|drop)(?:\\s+(?:the|this|these|two|three|\\d+|superseded|stale|duplicate|obsolete|old|open|remaining|product|pull\\s+requests?|prs?))*\\s*:?\\s*$`, "i"), GRANT_UNLABEL = new RegExp(`^\\s*${LEAD}(?:(?:merge|land|unlabel)(?:\\s+(?:the|this|these|two|three|\\d+|ready|passing|approved|product|pull\\s+requests?|prs?))*|remove(?:\\s+the)?\\s+(?:merge:shyam-review|shyam-review|review)(?:\\s+label)?(?:\\s+(?:from|on|off))?(?:\\s+(?:the|this|these|pull\\s+requests?|prs?))*)\\s*:?\\s*$`, "i");
const decisionActions = (t: string) => { const s = t.replace(/_/g, " "); return [...(CLOSE_ACT.test(s) ? ["close"] : []), ...(UNLABEL_ACT.test(s) ? ["unlabel"] : [])]; }, grantPreActs = (s: string) => [...(GRANT_CLOSE.test(s) ? ["close"] : []), ...(GRANT_UNLABEL.test(s) ? ["unlabel"] : [])];
const normMd = (t: string) => t.replace(/\[([A-Za-z0-9_.-]+(?:\/[A-Za-z0-9_.-]+)?)\s*#(\d+)\]\(https?:\/\/github\.com\/([A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+)\/pull\/(\d+)\/?\)/gi, (s, ref, n, r, p) => (ref.includes("/") ? ref : `shyamsivakumar/${ref}`).toLowerCase() === r.toLowerCase() && p === n ? `${ref}#${n}` : s);

function applyDecisionApprovals(text: string, approved: Set<string>): void {
  const trimmed = (text || "").replace(/\r\n?/g, "\n").trimStart();
  if (!trimmed.startsWith("Decisions:")) return;
  for (const line of trimmed.split("\n").slice(1)) {
    const m = line.match(/^\s*-\s+(\S+)\s+\((.+)\):\s*(.+?)\s*$/);
    if (!m) continue;
    const [, cardId, rawTitle, answer] = m, title = normMd(rawTitle), grant = PURE_YES.test(answer) && !COND_WORD.test(title), clauses = title.split(CLAUSE_SPLIT);
    let prevActs: string[] = [], cardNum = cardId.match(/-(\d+)$/)?.[1], ansActs = decisionActions(answer), fallbackActs = decisionActions(title).length || clauses.length !== 1 ? [] : decisionActions(`${cardId} ${answer}`);
    for (const clause of clauses) {
      const acts = decisionActions(clause), matches = [...clause.matchAll(PR_GROUP)];
      if (!matches.length) { const g = grantPreActs(clause); if (g.length === 1 && acts.length === 1 && !NEGATE_CLS.test(clause)) prevActs = g; else if (NEGATE_CLS.test(clause)) prevActs = []; continue; }
      const endOf = (g: RegExpMatchArray) => g.index! + g[0].length, chosen: Array<[RegExpMatchArray, string[]]> = [], ansBad = ansActs.length > 0 && (ansActs.length !== 1 || (acts.length ? !acts.includes(ansActs[0]) : prevActs.length ? !prevActs.includes(ansActs[0]) : fallbackActs.length ? (fallbackActs.length !== 1 || fallbackActs[0] !== ansActs[0]) : false)), doGrant = grant && !NEGATE_CLS.test(clause) && !ansBad;
      if (doGrant) {
        if (acts.length > 1) { prevActs = []; continue; }
        const pre0 = clause.slice(0, matches[0].index!), m0 = matches[0], prN = m0[2].match(/^#(\d+)$/)?.[1];
        if (CTX_PRE.test(pre0) || COND_WORD.test(pre0)) continue;
        let ambig = false, targets = [m0];
        for (let k = 1; k < matches.length; k++) {
          const gap = clause.slice(endOf(matches[k - 1]), matches[k].index!);
          if (/^\s*,?\s*or\s*$/i.test(gap)) { ambig = true; break; }
          if (LIST_SEP.test(gap)) targets.push(matches[k]); else break;
        }
        const pure = !clause.slice(endOf(matches[matches.length - 1])).trim() && matches.every((g, i) => i === 0 ? !pre0.trim() : LIST_SEP.test(clause.slice(endOf(matches[i - 1]), g.index!)));
        const rest = clause.slice(endOf(m0)), after = clause.slice(endOf(targets[targets.length - 1]));
        const fbOk = fallbackActs.length === 1 && !prevActs.length && matches.length === 1 && !!prN && (!cardNum || cardNum === prN) && /^\s*(?:(?:pr|pull\s+request)\s+)?$/i.test(pre0) && (fallbackActs[0] === "unlabel" ? /^(?:\s*passed(?:\s+(?:its|the)\s+gate|\s+(?:all\s+)?(?:\d+\s+)?(?:(?:pr|ci)\s+)?checks?)(?:\s+(?:on|at)\s+[0-9a-f]{7,40})?)?\s*[.!?]?\s*$/i : /^\s*[.!?]?\s*$/).test(rest);
        const gPre = grantPreActs(pre0), useActs = acts.length === 1 ? (gPre.length === 1 && gPre[0] === acts[0] && SAFE_AFTER.test(after) ? (prevActs = gPre) : []) : (prevActs.length === 1 ? (pure ? prevActs : []) : (fbOk ? fallbackActs : []));
        if (useActs.length !== 1 || ambig || /^\s*,?\s*or\s+#\d+/i.test(after)) continue;
        for (const gm of targets) chosen.push([gm, useActs]);
      } else {
        if (NEGATE_CLS.test(clause)) prevActs = [];
        let prevOk = false, curActs: string[] = [];
        for (let k = 0; k < matches.length; k++) {
          const gm = matches[k], gap = clause.slice(k === 0 ? 0 : endOf(matches[k - 1]), gm.index!);
          if (k > 0 && (LIST_SEP.test(gap) || /^\s*,?\s*or\s*$/i.test(gap))) { if (prevOk) chosen.push([gm, curActs]); continue; }
          const seg = gap.split(",").pop()!, tail = seg.split(COND_WORD).pop()!, tActs = decisionActions(tail);
          if (CTX_PRE.test(seg) || (COND_WORD.test(seg) && (k > 0 || /^\s*(?:(?:the|pr|pull\s+request|merge|merging|land|landing|close|closing|of)\s+)*$/i.test(tail)))) { prevOk = false; continue; }
          const base = tActs.length ? tActs : (k === 0 && acts.length ? acts : []);
          curActs = HOLD_ANS.test(answer) || HOLD_ANS.test(clause) || !base.length ? ["close", "unlabel"] : base;
          prevOk = true; chosen.push([gm, curActs]);
        }
      }
      for (const [gm, useActs] of chosen) {
        const repo = gm[1].toLowerCase(), hasSlash = repo.includes("/"), link = clause.slice(endOf(gm)).match(/^\]\(https?:\/\/github\.com\/([A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+)\/pull\/(\d+)(?:[/?#][^)]*)?\)/i);
        if (isMacOpsRepo(repo) || (!hasSlash && NOT_A_REPO.test(repo)) || (doGrant && link && (link[1].toLowerCase() !== (hasSlash ? repo : `shyamsivakumar/${repo}`) || link[2] !== gm[2].slice(1)))) continue;
        const prefix = hasSlash ? `full:${repo}` : `short:${repo}`, alt = hasSlash && repo.startsWith("shyamsivakumar/") ? `short:${repo.slice(15)}` : (!hasSlash ? `full:shyamsivakumar/${repo}` : "");
        for (const nm of gm[2].matchAll(/#(\d+)/g)) for (const act of useActs) {
          if (doGrant) approved.add(`${act}:${prefix}#${nm[1]}`);
          else { approved.delete(`${act}:${prefix}#${nm[1]}`); if (alt) approved.delete(`${act}:${alt}#${nm[1]}`); }
        }
      }
    }
  }
}
const parseDecisionApprovals = (text: string) => { const a = new Set<string>(); applyDecisionApprovals(text, a); return a; };
function splitSimpleArgs(cmd: string): string[] | undefined {
  const pipes = /[\r\n]/.test(cmd) ? undefined : listPipelines(cmd);
  if (!pipes || pipes.length !== 1 || pipes[0].stages.length !== 1) return undefined;
  const s = pipes[0].stages[0].trim(), args: string[] = [];
  for (let i = 0; i < s.length; ) {
    while (i < s.length && (s[i] === " " || s[i] === "\t")) i++;
    if (i >= s.length) break;
    let tok = "";
    while (i < s.length && s[i] !== " " && s[i] !== "\t") {
      const c = s[i];
      if (/[<>;&|()`{}]/.test(c)) return undefined;
      if (c === "'") { const e = s.indexOf("'", i + 1); if (e < 0) return undefined; tok += s.slice(i + 1, e); i = e + 1; }
      else if (c === '"') {
        for (i++; i < s.length && s[i] !== '"'; ) { if (s[i] === "$" || s[i] === "`" || (s[i] === "\\" && ++i >= s.length)) return undefined; tok += s[i++]; }
        if (i++ >= s.length) return undefined;
      } else if (c === "\\") { if (++i >= s.length) return undefined; tok += s[i++]; }
      else { if (/[$*?[\]~]/.test(c)) return undefined; tok += s[i++]; }
    }
    args.push(tok);
  }
  return args;
}
function isApprovedProductPrCmd(cmd: string, approved?: ReadonlySet<string>): boolean {
  const argv = approved?.size ? splitSimpleArgs(cmd) : undefined;
  if (!argv || argv.length < 5 || argv[0] !== "gh" || argv[1] !== "pr") return false;
  const sub = argv[2];
  if (sub !== "close" && sub !== "edit") return false;
  let num = "", repo = "", removed = "";
  for (let i = 3; i < argv.length; i++) {
    const a = argv[i];
    if (a === "-R" || a === "--repo") { if (repo || i + 1 >= argv.length) return false; repo = argv[++i]; }
    else if (a.startsWith("--repo=")) { if (repo) return false; repo = a.slice(7); }
    else if (sub === "close" && (a === "-c" || a === "--comment")) { if (i + 1 >= argv.length) return false; i++; }
    else if (sub === "close" && a.startsWith("--comment=")) continue;
    else if (sub === "edit" && a === "--remove-label") { if (removed || i + 1 >= argv.length) return false; removed = argv[++i]; }
    else if (sub === "edit" && a.startsWith("--remove-label=")) { if (removed) return false; removed = a.slice(15); }
    else if (/^\d+$/.test(a)) { if (num) return false; num = a; }
    else return false;
  }
  if (!num || !/^[A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+$/.test(repo) || isMacOpsRepo(repo) || (sub === "edit" && removed !== "merge:shyam-review")) return false;
  const act = sub === "close" ? "close" : "unlabel", lower = repo.toLowerCase(), slash = lower.indexOf("/");
  return approved!.has(`${act}:full:${lower}#${num}`) || (lower.slice(0, slash) === "shyamsivakumar" && approved!.has(`${act}:short:${lower.slice(slash + 1)}#${num}`));
}

// Sensitive-file rule scans paths commands open, not quoted-heredoc/prose payloads.
const DATA_CMD = /^(?:cat|cd|echo|mkdir|printf|pwd|rm|tee|ticket|coordq|t3mcp)$/;
const CMD_WORD = /^[ \t]*(?:"([^"]*)"|'([^']*)'|([^ \t;&|()<>'"]+))(?=$|[ \t;|&()<>])/;
const OPERATOR = /^<<(-?)[ \t]*(?:'([A-Za-z_][A-Za-z0-9_]*)'|"([A-Za-z_][A-Za-z0-9_]*)")(?=$|[ \t;|&()<>])/;
const PROSE_FLAG = /^(?:--(?:body|title|message|comment|description|notes|text|reason|details|what)|-m)$/;
const FILE_FLAG = /^(?:-[Ffio]|--(?:[a-z0-9-]+-)?(?:file|path|input|output|template))$/i;
const firstWord = (seg: string) => { const m = seg.match(CMD_WORD); return (m && (m[1] ?? m[2] ?? m[3])) || ""; };
const dataCmd = (seg: string) => { const w = firstWord(seg); return w === "gh" ? /^[ \t]*(?:"gh"|'gh'|gh)[ \t]+(?:issue|pr)[ \t]+(?:create|edit|comment|close)(?=$|[ \t])/.test(seg) : DATA_CMD.test(w); };
const isBlank = (s: string) => /^[ \t]*$/.test(s);
function skipDQ(s: string, i: number, rejectSub = false): number {
  for (let j = i + 1; j < s.length; j += s[j] === "\\" ? 2 : 1) {
    if (s[j] === '"') return j;
    if (rejectSub && ((s[j] === "$" && s[j + 1] === "(") || s[j] === "`")) return -1;
  }
  return -1;
}
type Pipe = { start: number; end: number; stages: string[] };
function listPipelines(line: string): Pipe[] | undefined {
  const pipes: Pipe[] = [];
  let stages: string[] = [], pipeStart = 0, segStart = 0, wordStart = true;
  const finish = (end: number, next: number) => { stages.push(line.slice(segStart, end)); pipes.push({ start: pipeStart, end, stages }); stages = []; pipeStart = segStart = next; wordStart = true; };
  for (let i = 0; i < line.length; i++) {
    const c = line[i];
    if (c === "\\") { if (i + 1 >= line.length || isBlank(line.slice(i + 1))) return undefined; i++; wordStart = false; continue; }
    if (c === "#" && wordStart) { finish(i, i); return pipes; }
    if (c === "'" || c === '"') { const end = c === "'" ? line.indexOf("'", i + 1) : skipDQ(line, i, true); if (end < 0) return undefined; i = end; wordStart = false; continue; }
    if (c === "(" || c === ")" || c === "`" || (wordStart && (c === "{" || c === "}"))) return undefined;
    if (c === ";") { finish(i, i + 1); continue; }
    if (c === "&") {
      if (line[i + 1] === "&") { finish(i, i + 2); i++; continue; }
      if (line[i - 1] !== ">" && line[i - 1] !== "<" && line[i + 1] !== ">") { finish(i, i + 1); continue; }
      wordStart = false; continue;
    }
    if (c === "|") {
      if (line[i + 1] === "|") { finish(i, i + 2); i++; continue; }
      stages.push(line.slice(segStart, i)); if (line[i + 1] === "&") i++; segStart = i + 1; wordStart = true; continue;
    }
    wordStart = /[ \t;|&()<>]/.test(c);
  }
  finish(line.length, line.length);
  return pipes;
}
const dataPipeline = (line: string, at: number) => { const p = listPipelines(line)?.find((x) => x.start <= at && at < x.end); return Boolean(p && p.stages.length > 0 && p.stages.every(dataCmd)); };
type Heredoc = { dash: string; delim: string; at: number };
function heredocOf(line: string): Heredoc | "unsafe" | undefined {
  let found: Heredoc | undefined, wordStart = true;
  for (let i = 0; i < line.length; i++) {
    const c = line[i];
    if (c === "\\") { i++; wordStart = false; continue; }
    if (c === "#" && wordStart) return found;
    if (c === "'" || c === '"') { const end = c === "'" ? line.indexOf("'", i + 1) : skipDQ(line, i); if (end < 0) return "unsafe"; i = end; wordStart = false; continue; }
    if (c === "<" && line[i + 1] === "<" && line[i - 1] !== "<" && line[i + 2] !== "<") {
      const m = found ? null : line.slice(i).match(OPERATOR);
      if (!m) return "unsafe";
      found = { dash: m[1], delim: m[2] ?? m[3], at: i }; i += m[0].length - 1; wordStart = false; continue;
    }
    wordStart = /[ \t;|&()<>]/.test(c);
  }
  return found;
}
const unquote = (s: string) => s.replace(/\\([\s\S])|'([^']*)'|"((?:\\[\s\S]|[^"\\])*)"/g, (_, b, q, d) => (b === "\n" ? "" : b) ?? q ?? d.replace(/\\\n/g, "").replace(/\\(["$`\\])/g, "$1"));
const rawScan = (s: string) => { const u = unquote(s); return `${s}\n${u}\n${unquote(u)}`; };
function maskSeg(seg: string, allowPrint = true): string {
  const cmd = firstWord(seg), payload = (allowPrint ? /^(?:coordq|t3mcp|echo|printf)$/ : /^(?:coordq|t3mcp)$/).test(cmd), prose = /^(?:gh|ticket|coordq|t3mcp)$/.test(cmd);
  let out = "", prev = "", redir = false, endFlags = false, i = 0;
  while (i < seg.length) {
    if (seg[i] === " " || seg[i] === "\t") { out += seg[i++]; continue; }
    if (seg[i] === "<" || seg[i] === ">") { let j = i; while (j < seg.length && /[<>|&]/.test(seg[j])) j++; out += seg.slice(i, j); redir = true; i = j; continue; }
    let j = i, qStart = -1, qEnd = -1, eqPos = -1, clean = true;
    while (j < seg.length && !/[ \t<>]/.test(seg[j])) {
      if (seg[j] === "\\") { clean = false; j += Math.min(2, seg.length - j); }
      else if (seg[j] === '"') { const e = skipDQ(seg, j); clean = false; j = e < 0 ? seg.length : e + 1; }
      else if (seg[j] === "'") {
        const e = seg.indexOf("'", j + 1);
        if (e < 0) return seg;
        if (qStart < 0 && (j === i || (eqPos === j - 1 && eqPos > i))) { qStart = j; qEnd = e; } else clean = false;
        j = e + 1;
      } else { if (seg[j] === "=" && eqPos < 0 && qStart < 0) eqPos = j; j++; }
    }
    const tok = seg.slice(i, j), unq = unquote(tok), isFd = !redir && (seg[j] === "<" || seg[j] === ">") && /^(?:\d+|&|\{[A-Za-z_]\w*\})$/.test(tok), isEnd = !endFlags && !redir && unq === "--", inFileArg = !endFlags && !redir && !isFd && FILE_FLAG.test(prev), flag = !inFileArg && eqPos >= 0 ? unq.slice(0, unq.indexOf("=")) : prev, body = qStart >= 0 ? seg.slice(qStart + 1, qEnd) : "";
    if (cmd === "printf" && !endFlags && !redir && !isFd && (unq === "-v" || unq.startsWith("-v"))) return rawScan(seg);
    const optFlag = !endFlags && (inFileArg || eqPos >= 0 || /^-[A-Za-z-]/.test(prev));
    const mask = !isEnd && !inFileArg && clean && !redir && !isFd && qStart >= 0 && qEnd === j - 1 && ((prose && !endFlags && PROSE_FLAG.test(flag)) || (payload && (!optFlag || PROSE_FLAG.test(flag)) && /[ \t]/.test(body) && !body.replace(/https?:\/\/[^ \t]+/g, "").includes("/")));
    endFlags ||= isEnd; out += mask ? seg.slice(i, qStart) + "''" : (unq === tok ? tok : `${tok} ${unq}`); if (!redir && !isFd) prev = mask || isEnd || inFileArg ? "" : unq; redir = false; i = j;
  }
  return out;
}
const writesFile = (stages: string[]) => stages.some((s) => firstWord(s) === "tee" || />/.test(s.replace(/\\[\s\S]|'[^']*'|"(?:\\[\s\S]|[^"\\])*"/g, "")));
function maskProse(line: string): string {
  const pipes = listPipelines(line);
  return !pipes ? rawScan(line) : pipes.map((p) => (!p.stages.every(dataCmd) ? p.stages.map(rawScan) : p.stages.map((s) => maskSeg(s, !writesFile(p.stages)))).join(" | ")).join(" ; ") + line.slice(pipes[pipes.length - 1].end);
}
const COMPOUND = /^(?:if|then|elif|else|for|while|until|do|case|select|function|coproc|time|trap|!|alias|shopt|eval|source|\.)$/;
const isOpenScope = (pipes: Pipe[] | undefined) => !pipes || pipes.some((p) => (p.stages.length > 1 && p.stages.some(isBlank)) || p.stages.some((s) => COMPOUND.test(firstWord(s))));
function scanText(cmd: string): string {
  const lines = cmd.split("\n"), kept: string[] = [];
  let wroteHeredoc = false, hasBgExec = false;
  for (let i = 0; i < lines.length; i++) {
    const pipes = listPipelines(lines[i]);
    if (isOpenScope(pipes) || /\u00a0/.test(lines[i])) return rawScan(cmd);
    const nonData = !pipes!.every((p) => p.stages.every((s) => isBlank(s) || dataCmd(s)));
    if (wroteHeredoc && nonData) return rawScan(cmd);
    if (nonData && /(?:^|[^>&])&(?:$|[^>&])/.test(lines[i].replace(/\\[\s\S]|'[^']*'|"(?:\\[\s\S]|[^"\\])*"/g, ""))) hasBgExec = true;
    kept.push(maskProse(lines[i]));
    const open = heredocOf(lines[i]);
    if (!open) continue;
    if (open === "unsafe" || !dataPipeline(lines[i], open.at)) return rawScan(cmd);
    const hp = pipes!.find((p) => p.start <= open.at && open.at < p.end)!;
    if (writesFile(hp.stages)) {
      wroteHeredoc = true;
      if (hasBgExec || pipes!.some((p) => p.start > hp.end && !p.stages.every((s) => isBlank(s) || dataCmd(s)))) return rawScan(cmd);
    }
    const close = lines.findIndex((l, j) => j > i && (l === open.delim || (open.dash && l.replace(/^\t+/, "") === open.delim)));
    if (close < 0) return rawScan(cmd);
    kept.push(...lines.slice(i + 1, close).map(() => ""));
    i = close;
  }
  return kept.join("\n");
}

function checkBash(cmd: string, approved?: ReadonlySet<string>): string | undefined {
  const dispatched = dispatchText(cmd);
  for (const [re, why] of DENY) {
    if (!re.test(dispatched)) continue;
    if (re === GH_PR_RE && isApprovedProductPrCmd(cmd, approved)) continue;
    return why;
  }
  const rmWhy = checkRm(dispatched);
  if (rmWhy) return rmWhy;
  const clob = checkClobber(dispatched);
  if (clob) return clob;
  const lsP = cmd.includes("\n") ? undefined : listPipelines(cmd);
  if (SECRET_PATH.test(scanText(cmd)) && !(lsP && lsP.length === 1 && lsP[0].stages.length === 1 && firstWord(lsP[0].stages[0]) === "ls" && !/[<>]/.test(lsP[0].stages[0]))) return "touches a secret file (.env, auth.json, keys, T3 settings)";
  return undefined;
}

function checkWrite(p: string, cwd: string): string | undefined {
  const a = abs(p, cwd);
  if (SECRET_PATH.test(a)) return "secret file";
  if (WRITE_OK.some((d) => a.startsWith(d) || a + "/" === d)) return undefined;
  return `the coordinator writes only in ${COORD}, its own skills folder and temp dirs; send repo changes to a T3 thread`;
}

// ---------- tick budget (COORD_TICK_RUN=1 only) ----------
const TICK_WRAP_EDIT = new Set(["loop/ticks.log", "loop/decisions.md", "decisions.json"]);
const TICK_WRAP_WRITE = new Set(["decisions.json"]);
const TICK_WRAP_APPEND = new Set(["loop/ticks.log", "loop/decisions.md"]);
const TICK_WRAP_MAX_CALLS = 3;
const TICK_WRAP_BASH_TIMEOUT_S = 15;

export interface TickBudgetState {
  enabled: boolean; startedAt: number; softBudgetMs: number; hardBudgetMs: number; bashTimeoutS: number; wrapCalls: number;
}

const posInt = (raw: string | undefined, fallback: number) => {
  const n = Number(raw);
  return Number.isFinite(n) && n > 0 ? Math.floor(n) : fallback;
};

export function tickBudgetConfig(env: NodeJS.ProcessEnv = process.env, nowMs = Date.now()): TickBudgetState {
  const softS = posInt(env.COORD_TICK_BUDGET_S, 420);
  const hardS = Math.max(softS, posInt(env.COORD_TICK_HARD_BUDGET_S, Math.max(softS, 540)));
  return {
    enabled: env.COORD_TICK_RUN === "1", startedAt: nowMs,
    softBudgetMs: softS * 1000, hardBudgetMs: hardS * 1000,
    bashTimeoutS: Math.min(hardS, posInt(env.COORD_TICK_BASH_TIMEOUT_S, 120)), wrapCalls: 0,
  };
}

function isTickWrapFile(p: string, cwd: string, allowed: ReadonlySet<string>): boolean {
  if (!p) return false;
  const full = abs(p.replace(/^(?:\$HOME|\$\{HOME\})(?=\/|$)/, HOME), cwd);
  return full.startsWith(COORD + "/") && allowed.has(path.relative(COORD, full));
}

function isTickWrapAppendBash(cmd: string, cwd: string): boolean {
  const trimmed = (cmd || "").trim();
  if (!trimmed || trimmed.includes("\n")) return false;
  const pipes = listPipelines(trimmed);
  if (!pipes || pipes.length !== 1 || pipes[0].stages.length !== 1) return false;
  const seg = pipes[0].stages[0].trim();
  const word = firstWord(seg);
  if (word !== "echo" && word !== "printf") return false;
  let target: string | undefined;
  for (let i = 0; i < seg.length; i++) {
    const c = seg[i];
    if (c === "\\") { i++; continue; }
    if (c === "'" || c === '"') { const end = c === "'" ? seg.indexOf("'", i + 1) : skipDQ(seg, i, true); if (end < 0) return false; i = end; continue; }
    if (c === "<") return false;
    if (c === ">") {
      if (seg[i + 1] !== ">" || seg[i + 2] === ">" || target !== undefined) return false;
      let j = i + 2;
      while (j < seg.length && (seg[j] === " " || seg[j] === "\t")) j++;
      const start = j;
      while (j < seg.length && !/[ \t<>]/.test(seg[j])) {
        if (seg[j] === "\\") { j += Math.min(2, seg.length - j); continue; }
        if (seg[j] === "'" || seg[j] === '"') { const end = seg[j] === "'" ? seg.indexOf("'", j + 1) : skipDQ(seg, j, true); if (end < 0) return false; j = end + 1; continue; }
        j++;
      }
      if (j === start) return false;
      target = unquote(seg.slice(start, j)); i = j - 1;
    }
  }
  return Boolean(target && isTickWrapFile(target, cwd, TICK_WRAP_APPEND));
}

function clampBashTimeout(input: Record<string, any>, capS: number): void {
  const cap = Math.max(1, capS), t = input.timeout;
  if (typeof t !== "number" || !Number.isFinite(t) || t <= 0 || t > cap) input.timeout = cap;
}

export function applyTickBudget(name: string, input: Record<string, any>, cwd: string, state: TickBudgetState, nowMs = Date.now()): string | undefined {
  if (!state.enabled) return undefined;
  const elapsedMs = Math.max(0, nowMs - state.startedAt), elapsedS = Math.floor(elapsedMs / 1000);
  const remainingHardS = Math.floor((state.hardBudgetMs - elapsedMs) / 1000);
  if (elapsedMs >= state.hardBudgetMs) {
    return `tick hard time cap reached (${elapsedS}s/${Math.round(state.hardBudgetMs / 1000)}s): stop all tool calls and output your final NOOP / ALERT: / HARNESS: reply now`;
  }
  if (elapsedMs >= state.softBudgetMs) {
    const fileArg = String(input.path || input.file_path || "");
    const wrapFile = (name === "edit" && isTickWrapFile(fileArg, cwd, TICK_WRAP_EDIT)) || (name === "write" && isTickWrapFile(fileArg, cwd, TICK_WRAP_WRITE));
    const wrapBash = name === "bash" && isTickWrapAppendBash(String(input.command || ""), cwd);
    if ((!wrapFile && !wrapBash) || state.wrapCalls >= TICK_WRAP_MAX_CALLS) {
      return `tick time budget reached (${elapsedS}s/${Math.round(state.softBudgetMs / 1000)}s): stop investigating, append your loop/ticks.log line with what you have if not yet written, and output your final NOOP / ALERT: / HARNESS: reply now`;
    }
    state.wrapCalls += 1;
    if (wrapBash) clampBashTimeout(input, Math.min(TICK_WRAP_BASH_TIMEOUT_S, remainingHardS));
    return undefined;
  }
  if (name === "bash") clampBashTimeout(input, Math.min(state.bashTimeoutS, remainingHardS));
  return undefined;
}

// ---------- backups ----------
// The coordinator folder has no git, so every edit/write of an existing file first
// copies it to ~/.pi/agent-coordinator/backups/<day>/<time>/<relative path>.
function backup(p: string, cwd: string) {
  const a = abs(p, cwd);
  try {
    if (!a.startsWith(COORD + "/") || !fs.statSync(a).isFile()) return;
    const now = new Date().toISOString();
    const dest = path.join(SELF, "backups", now.slice(0, 10), now.slice(11, 19).replace(/:/g, ""), path.relative(COORD, a));
    fs.mkdirSync(path.dirname(dest), { recursive: true });
    fs.copyFileSync(a, dest);
  } catch { /* new file: nothing to back up */ }
}

// ---------- mirror ----------
// The phone relay (Claude "Pi - Coordinator") only shows the turns Shyam
// starts from the phone. Every coordinator reply is mirrored there as one
// "Mirror:" message, so the phone shows the whole session. Each assistant
// message that has text is its own mirror, sent in order through one queue
// so two sends never interleave. The mirror goes to exactly one terminal,
// the relay, and a relay that is down only costs the mirror, never the turn.
const MIRROR_TERMINAL = "pi-coord-phone";
const PHONE_MARKER = "From Shyam (phone):";
const TICK_MARKER = "Tick (";
// How much of Shyam's own message the phone shows above the reply, and
// how much of a custom message starts a run with no prompt of its own.
// Both are counts of characters, and both end in an ellipsis.
const MIRROR_QUOTE_MAX = 600;
const EVENT_QUOTE_MAX = 300;
const HC = process.env.COORD_HC_BIN || path.join(HOME, ".local/bin/hc");

function runHc(args: string[]): Promise<string> {
  return new Promise((resolve, reject) => {
    execFile(HC, args, { timeout: 15000, maxBuffer: 4 * 1024 * 1024 }, (err, stdout) => {
      if (err) reject(err);
      else resolve(stdout || "");
    });
  });
}

function assistantText(m: any): string {
  const c = m?.content;
  if (typeof c === "string") return c;
  if (!Array.isArray(c)) return "";
  return c
    .filter((x: any) => x && x.type === "text" && typeof x.text === "string")
    .map((x: any) => x.text)
    .join("\n");
}

const flat = (s: string) => (s || "").replace(/\s+/g, " ").trim();

// The text of a custom message that starts a run: a string, or the text
// blocks of an array content.
// A custom message that starts a run: a string, or a message whose
// content is a string or a list of blocks.
type CustomMessage = string | { content?: string | Array<{ type?: string; text?: string }> } | undefined;

function customText(message: CustomMessage): string {
  if (!message) return "";
  if (typeof message === "string") return message;
  const c = message.content;
  if (typeof c === "string") return c;
  if (!Array.isArray(c)) return "";
  return c
    .filter((x) => x && x.type === "text" && typeof x.text === "string")
    .map((x) => x.text as string)
    .join("\n");
}

// Shyam's own message as quoted lines: one "> " per line, the line breaks
// kept, so the phone can tell his words from the reply. A message longer
// than max is cut and ends with an ellipsis. The cut counts characters,
// not code units, so an emoji is never split in half.
function quoteText(text: string, max: number): string {
  const t = (text || "").replace(/\r\n?/g, "\n").trim();
  if (!t) return "";
  const chars = Array.from(t);
  const cut = chars.length > max ? chars.slice(0, max - 1).join("") + "…" : t;
  return cut
    .split("\n")
    .map((line) => (line.trim() ? "> " + line : ">"))
    .join("\n");
}

// The phone marker goes, so the quote holds Shyam's words and not the
// relay's wrapper.
function stripPhone(input: string): string {
  const s = input || "";
  const i = s.indexOf(PHONE_MARKER);
  if (i < 0) return s.trim();
  return (s.slice(0, i) + " " + s.slice(i + PHONE_MARKER.length)).trim();
}

// The kind of one mirror: "you" (typed here), "phone", "tick" or "event".
// A run with no prompt of its own is an event: its reply is still the
// coordinator talking, so it belongs on the phone.
export function mirrorLabel(input: string): string {
  const t = flat(input);
  if (!t) return "event";
  // A phone turn is labelled, not skipped: the relay forwards Shyam's
  // message but never sees the reply, so the phone needs the mirror.
  if (t.includes(PHONE_MARKER)) return "phone";
  if (t.startsWith(TICK_MARKER)) return "tick";
  return "you";
}

// The mirror text for one assistant message, or "" when it is not mirrored.
// The kind sits on its own first line, Shyam's own message is quoted under
// it, and the reply keeps its line breaks, bullets and table rows: the
// phone reads a paragraph otherwise.
export function mirrorText(input: string, reply: string, custom?: CustomMessage): string {
  // A carriage return would act as an Enter in the relay's terminal, so it
  // goes; the trailing blank lines go; every other line break stays.
  const body = (reply || "").replace(/\r\n?/g, "\n").replace(/\s+$/, "");
  if (!body.trim()) return "";
  const kind = mirrorLabel(input);
  // A tick that found nothing to do says so and stays off the phone.
  if (kind === "tick" && body.trim() === "NOOP") return "";
  // A tick has no message of Shyam's to quote, so it shows only its kind.
  let quote = "";
  if (kind === "you") quote = quoteText(input, MIRROR_QUOTE_MAX);
  else if (kind === "phone") quote = quoteText(stripPhone(input), MIRROR_QUOTE_MAX);
  else if (kind === "event") quote = quoteText(customText(custom), EVENT_QUOTE_MAX);
  const head = `Mirror: ${kind}`;
  return quote ? `${head}\n${quote}\n\n${body}` : `${head}\n\n${body}`;
}

// Sends one mirror message to the relay. A missing or dead relay is skipped.
export async function sendMirror(text: string): Promise<boolean> {
  if (!text) return false;
  try {
    const listed = JSON.parse(await runHc(["ls", "--json"]));
    const terms = (listed.terminals || []).filter(
      (t: any) => t?.name === MIRROR_TERMINAL && t?.state === "live",
    );
    if (!terms.length) return false;
    await runHc(["send", terms[0].address, text]);
    return true;
  } catch {
    return false;
  }
}

// One queue for every send, so two mirrors never interleave on the relay.
let mirrorQueue: Promise<unknown> = Promise.resolve();

function enqueueMirror(text: string): void {
  mirrorQueue = mirrorQueue.then(() => sendMirror(text)).catch(() => undefined);
}

// Waits for every queued mirror to finish. The probe uses it to read the
// sends after the events have been delivered.
export function flushMirrors(): Promise<unknown> {
  return mirrorQueue;
}

// ---------- status ----------
const STATUS_KEY = "coordinator-status";
const STATUS_BIN = process.env.COORD_STATUS_BIN || path.join(HOME, ".local/bin/status_line.py");
const STATUS_TIMEOUT_MS = posInt(process.env.COORD_STATUS_TIMEOUT_MS, 5000);
const STATUS_MIN_MS = posInt(process.env.COORD_STATUS_MIN_MS, 60_000);
const T3MCP_BIN = process.env.COORD_T3MCP_BIN || path.join(HOME, ".local/bin/t3mcp");
const FLOOR_WAKE_ON = process.env.COORD_FLOOR_WAKE !== "0" && process.env.COORD_TICK_RUN !== "1";
const FLOOR_MIN_LIVE = posInt(process.env.COORD_FLOOR_MIN_LIVE, 10);
const FLOOR_MIN_COOLDOWN_MS = 10 * 60_000;
const FLOOR_COOLDOWN_MS = Math.max(FLOOR_MIN_COOLDOWN_MS, posInt(process.env.COORD_FLOOR_COOLDOWN_MS, FLOOR_MIN_COOLDOWN_MS));
const FLOOR_WAKE_LOG = process.env.COORD_FLOOR_WAKE_LOG || path.join(HOME, ".local/state/coordinator/floor-wake.jsonl");
const LIVE_THREADS_ARGS = JSON.stringify({ allProjects: true, limit: 1, statuses: ["running", "starting", "queued"], includeSubagents: false });
const CONTINUE_PROMPT = "Continue.", AUTOCONTINUE_ON = process.env.COORD_AUTOCONTINUE !== "0" && process.env.COORD_TICK_RUN !== "1";
const AUTOCONTINUE_MAX_STALLS = posInt(process.env.COORD_AUTOCONTINUE_MAX_STALLS, 3), AUTOCONTINUE_MAX_TURNS = posInt(process.env.COORD_AUTOCONTINUE_MAX_TURNS, 12);
const AUTOCONTINUE_LOG = process.env.COORD_AUTOCONTINUE_LOG || path.join(HOME, ".local/state/coordinator/autocontinue.jsonl");
const DECISION_QUEUE_MOD = process.env.COORD_DECISION_QUEUE_MOD || path.join(HOME, ".local/bin/decision_queue.py");
const DQ_ENQUEUE_PY = "import importlib.util,json,sys; s=importlib.util.spec_from_file_location('decision_queue',sys.argv[1]); m=importlib.util.module_from_spec(s); s.loader.exec_module(m); print(json.dumps(m.enqueue(json.loads(sys.argv[2])),default=str))";
type StatusSnapshot = { merges: number; open_prs_at_gate: number; round_cap_prs: number; stalled_attempts: number; blocked_providers: number; unreadable_lines: number; oldest_waiting_on_shyam: { id: string; age_minutes: number } | null };
const nonNegInt = (v: any): number | null => (typeof v === "number" && Number.isInteger(v) && v >= 0 ? v : null);
const cleanText = (s: string) => s.replace(/[\x00-\x1f\x7f]/g, " ").replace(/\s+/g, " ").trim();

function parseStatusLine(stdout: string): string {
  const first = (stdout || "").split(/\r?\n/).map((line) => line.trim()).find(Boolean) || "";
  return first.replace(/[\x00-\x1f\x7f]/g, " ").replace(/\s+/g, " ").trim();
}
export function parseStatusJson(stdout: string): StatusSnapshot | null {
  try {
    const raw = JSON.parse(String(stdout || "").trim());
    if (!raw || typeof raw !== "object" || Array.isArray(raw)) return null;
    const merges = nonNegInt(raw.merges), gate = nonNegInt(raw.open_prs_at_gate), roundCap = nonNegInt(raw.round_cap_prs), stalled = nonNegInt(raw.stalled_attempts);
    if (merges === null || gate === null || roundCap === null || stalled === null) return null;
    const ow = raw.oldest_waiting_on_shyam, oid = ow && typeof ow === "object" && typeof ow.id === "string" ? cleanText(ow.id).slice(0, 80) : "";
    const oldest = oid && nonNegInt(ow.age_minutes) !== null ? { id: oid, age_minutes: ow.age_minutes } : null;
    return { merges, open_prs_at_gate: gate, round_cap_prs: roundCap, stalled_attempts: stalled, blocked_providers: nonNegInt(raw.blocked_providers) ?? 0, unreadable_lines: nonNegInt(raw.unreadable_lines) ?? 0, oldest_waiting_on_shyam: oldest };
  } catch { return null; }
}
export function parseLiveThreadCount(stdout: string): number | null {
  try {
    const raw = JSON.parse(String(stdout || "").trim());
    if (!raw || typeof raw !== "object" || Array.isArray(raw)) return null;
    if ("total" in raw) return nonNegInt(raw.total);
    if (Array.isArray(raw.threads) && raw.nextCursor == null) return raw.threads.length;
    return null;
  } catch { return null; }
}
const formatStatusLine = (s: StatusSnapshot): string => {
  const o = s.oldest_waiting_on_shyam, wait = !o ? "none" : (() => { const h = Math.floor(o.age_minutes / 60), r = o.age_minutes % 60; return `${o.id}(${!h ? `${r}m` : (r ? `${h}h${r}m` : `${h}h`)})`; })();
  return `merges=${s.merges} gate=${s.open_prs_at_gate} round_cap=${s.round_cap_prs} stalled=${s.stalled_attempts} blocked=${s.blocked_providers} waiting_shyam=${wait} unreadable=${s.unreadable_lines}`;
};
const readyWorkCount = (s: StatusSnapshot): number => s.open_prs_at_gate + s.round_cap_prs + s.stalled_attempts;
const extractWorkRefs = (t: string): string[] => [...new Set(((t || "").match(/\b(?:[A-Z]{2,8}-\d+|[A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+#\d+|(?:PR|issue|ticket)\s*#\d+)\b/gi) || []).map((x) => cleanText(x).replace(/\s+#/, "#")))].slice(0, 3);
const describeReadyWork = (s: StatusSnapshot): string => [
  s.stalled_attempts > 0 ? `stalled=${s.stalled_attempts}` : "", s.open_prs_at_gate > 0 ? `gate=${s.open_prs_at_gate}` : "",
  s.round_cap_prs > 0 ? `round_cap=${s.round_cap_prs}` : "", s.oldest_waiting_on_shyam?.id ? `waiting=${s.oldest_waiting_on_shyam.id}` : "",
].filter(Boolean).join(" ") || `ready=${readyWorkCount(s)}`;
const IRREVERSIBLE_PATTERNS: Array<[string, RegExp]> = [
  ["merge", /\b(?:merge|merging|land|landing|(?:be|get)\s+merged|merge[\s_-]?(?:authority|hold)|merge:shyam-review)\b/i],
  ["push_to_main", /\b(?:push(?:ed|ing)?[`'"]?(?:\s+\S+){0,4}\s+(?:to\s+)?[`'"]?(?:[^\s`'"]+[:/])?(?:refs\/heads\/)?main(?=$|[\s`'".,!?;:)])|force[\s-]?push(?:ed|ing)?\b)/i],
  ["close_issue", /\bclos(?:e|ing)\s+(?:(?:an?|the|this|these|all)\s+)?(?:issue|ticket|pr|pull\s+request)s?(?:\s*#\d+)?\b|\bclos(?:e|ing)\s+#\d+\b|\b(?:issue|ticket|pr|pull\s+request)s?(?:\s*#\d+)?\s+(?:be|get)\s+closed\b/i],
  ["spend", /\b(?:spend(?:ing)?|budget|billing|credits?|pay(?:ing|ment)?)\b|\$\d+(?:\.\d+)?/i],
  ["permissions", /\b(?:permissions?|grant(?:ing)?\s+access|elevat(?:e|ing)\s+privileges?|sudo|deny[\s_-]?rules?)\b/i],
  ["delete_data", /\b(?:delet(?:e|ing)|(?:be|get)\s+deleted|wipe|wiping|purg(?:e|ing)|truncat(?:e|ing)|drop(?:ping)?\s+(?:the\s+)?(?:table|db|database)|rm\s+-[a-z]*r[a-z]*f?)\b/i],
];
const ASK_LINE_RE = /\?|\b(?:please\s+(?:approve|confirm|decide|advise|ok)|(?:do\s+you|would\s+you)\s+(?:approve|confirm|want|like)|ok(?:ay)?\s+to|go\s+ahead|proceed\s+with|permission\s+(?:to|required|needed)|(?:can|should|may)\s+(?:i|we)|(?:need(?:s|ed)?|awaiting)\s+(?:your\s+|shyam['’]?s\s+)?(?:ok|approval|permission|confirmation|decision|sign-?off)|decision\s+(?:needed|required)|waiting\s+(?:on|for)\s+shyam|without\s+(?:your|shyam['’]?s)\s+(?:ok|approval))\b/i;
const DIRECT_ASK_RE = /(?:^|\n)\s*shyam[,:]|\(recommended:|\b(?:please\s+(?:approve|confirm|decide)|do\s+you\s+(?:approve|confirm)|ok(?:ay)?\s+to\s+(?:proceed|go\s+ahead)|go\s+ahead|(?:can|should|may)\s+(?:i|we)\s+(?:proceed|go\s+ahead)|permission\s+(?:to|required|needed)|needs?\s+shyam|waiting\s+(?:on|for)\s+shyam|decision\s+(?:needed|required)|(?:need(?:s|ed)?|awaiting)\s+(?:your\s+|shyam['’]?s\s+)?(?:ok|approval|permission|confirmation|decision|sign-?off))\b/i;
export function detectIrreversibleAsk(text: string): string | null {
  const s = (text || "").trim();
  if (!s) return null;
  const direct = DIRECT_ASK_RE.test(s), chunks = s.split(/\n+|(?<=[.!?])\s+/);
  for (const [kind, re] of IRREVERSIBLE_PATTERNS) if ((direct && re.test(s)) || chunks.some((c) => re.test(c) && ASK_LINE_RE.test(c))) return kind;
  return null;
}
const logAutoContinue = (entry: Record<string, any>): void => {
  try { fs.mkdirSync(path.dirname(AUTOCONTINUE_LOG), { recursive: true }); fs.appendFileSync(AUTOCONTINUE_LOG, JSON.stringify({ ts: Date.now() / 1000, ...entry }) + "\n"); } catch {}
};
const logFloorWake = (entry: Record<string, any>): void => {
  try { fs.mkdirSync(path.dirname(FLOOR_WAKE_LOG), { recursive: true }); fs.appendFileSync(FLOOR_WAKE_LOG, JSON.stringify({ ts: Date.now() / 1000, ...entry }) + "\n"); } catch {}
};

function hasStatusUi(ctx: any): boolean {
  if (!ctx || ctx.hasUI === false) return false;
  if (ctx.mode && ctx.mode !== "tui" && ctx.mode !== "rpc") return false;
  return typeof ctx.ui?.setStatus === "function";
}

// ---------- wake ----------
const WAKE_MIN = Number(process.env.COORD_WAKE_MIN || 30);
const TICK_PROMPT = process.env.COORD_TICK_PROMPT ||
  "Push on the rest of the backlog and complete it: read the latest EVENT lines and loop/tick.md, clear every stopped, failed or idle item, then report.";

export default function (pi: any) {
  let ctxRef: any;
  let lastActivity = Date.now();
  let wakeOn = process.env.COORD_WAKE !== "0";
  let timer: any;
  const approvedPrs = new Set<string>();
  const recordApprovals = (text: string) => applyDecisionApprovals(text, approvedPrs);
  const tickBudget = tickBudgetConfig();

  pi.on("tool_call", async (event: any, ctx: any) => {
    const cwd = ctx?.cwd || process.cwd();
    const name = event.toolName;
    const input = event.input || {};
    let why: string | undefined;
    if (typeof name === "string" && name.startsWith("bgmon_")) {
      const observation = name === "bgmon_inspect" || name === "bgmon_watch" ||
        (name === "bgmon_events" && input.action === "list");
      if (!observation) why = "monitor execution and control belong to the lane; only observation tools are allowed";
    }
    else if (name === "bash") why = checkBash(String(input.command || ""), approvedPrs);
    else if (name === "write" || name === "edit") why = checkWrite(String(input.path || input.file_path || ""), cwd);
    else if (name === "read" && SECRET_PATH.test(abs(String(input.path || ""), cwd))) why = "secret file";
    if (why) return { block: true, reason: `Coordinator guard: ${why}. Do not work around it; route it or park it in loop/decisions.md.` };
    const budgetWhy = applyTickBudget(name, input, cwd, tickBudget);
    if (budgetWhy) return { block: true, reason: `Coordinator guard: ${budgetWhy}.` };
    if (name === "write" || name === "edit") backup(String(input.path || input.file_path || ""), cwd);
  });

  const touch = (_e: any, ctx: any) => { lastActivity = Date.now(); if (ctx) ctxRef = ctx; };
  pi.on("session_start", touch);
  pi.on("agent_start", (e: any, ctx: any) => { touch(e, ctx); settleGen += 1; });
  pi.on("input", touch);

  // The newest user input, which names the mirror, and the prompt that
  // started the current run. The input event fires for every message Shyam
  // sends, including one that joins a run that is already going, so the
  // label of a reply is the input it answers.
  let latestInput = "";
  let runPrompt = "";
  // The custom message that started a run with no prompt of its own.
  let runCustom: CustomMessage = undefined;
  let lastAssistantText = "", settleGen = 0, noProgress = 0, continueTurns = 0, parkedWork = "", parkInFlight = false;
  let prevContinue: { ready: number; merges: number } | null = null, pendingContinue: { ctx: any; settleId: number; msgText: string } | undefined, dqChild: any;
  const resetAutoContinue = () => { prevContinue = null; noProgress = 0; continueTurns = 0; parkedWork = ""; };
  const isAutoPrompt = (t: string) => { const s = t.trim(); return s === CONTINUE_PROMPT || s === TICK_PROMPT; };
  pi.on("input", (event: any) => {
    if (typeof event?.text === "string" && event.text.trim()) {
      latestInput = event.text;
      recordApprovals(event.text);
      settleGen += 1;
      if (!isAutoPrompt(event.text)) resetAutoContinue();
    }
  });
  pi.on("before_agent_start", (event: any) => {
    lastAssistantText = "";
    settleGen += 1;
    if (event?.messageType === "user" && typeof event.prompt === "string" && event.prompt.trim()) {
      runPrompt = event.prompt;
      latestInput = event.prompt;
      runCustom = undefined;
      recordApprovals(event.prompt);
      if (!isAutoPrompt(event.prompt)) resetAutoContinue();
      return;
    }
    // A run that no user message started (a custom message such as a
    // GitHub-bot note, a continuation) has no label of its own: the
    // previous run's input must not name it. The custom message is
    // quoted when it carries text.
    if (event?.messageType === "custom") {
      runPrompt = "";
      latestInput = "";
      runCustom = event.message as CustomMessage;
      resetAutoContinue();
      return;
    }
    if (event?.messageType) {
      runPrompt = "";
      latestInput = "";
      runCustom = undefined;
      resetAutoContinue();
    }
  });

  pi.on("message_end", (event: any, ctx: any) => {
    if (event?.message?.role !== "assistant") return;
    const text = assistantText(event.message);
    if (!text.trim()) return;
    // Only the interactive coordinator session mirrors. A headless tick run
    // (pi -p) is not a coordinator turn Shyam is watching.
    if (ctx?.mode && ctx.mode !== "tui") return;
    lastAssistantText = text;
    const mirror = mirrorText(latestInput || runPrompt, text, runCustom);
    if (!mirror) return;
    // Fire and forget: the turn never waits on the relay.
    enqueueMirror(mirror);
  });

  // Reload in place once idle when the installed extension or rules change,
  // so a long-running session never keeps running old harness code.
  const WATCHED = [path.join(SELF, "extensions/coordinator.ts"), path.join(SELF, "AGENTS.md")];
  const stamp = () => WATCHED.map((f) => { try { return fs.statSync(f).mtimeMs; } catch { return 0; } }).join(",");
  const loadedStamp = stamp();
  let reloadSentAt = 0;
  const reloadIfChanged = () => {
    // Retry after 5 minutes in case the command was dropped; a real reload replaces this instance.
    if (Date.now() - reloadSentAt < 300_000 || stamp() === loadedStamp) return false;
    reloadSentAt = Date.now();
    pi.sendUserMessage("/harness-reload", { expandPromptTemplates: true });
    return true;
  };
  pi.registerCommand("harness-reload", {
    description: "Reload the coordinator extension and rules",
    handler: async (_args: string, ctx: any) => { await ctx.reload(); return; },
  });

  let statusCtx: any;
  let lastStatus = "";
  let lastStatusAt = 0;
  let statusInFlight = false;
  let statusPending = false;
  let statusGen = 0;
  let statusChild: any;
  let closed = false;
  let lastTickMono: number | null = null;
  let floorInFlight = false;
  let floorChild: any;
  const monoNow = (): number => performance.now();
  const isBusy = (ctx: any): boolean => {
    try { return ctx?.isIdle?.() !== true || ctx?.hasPendingMessages?.() === true; } catch { return true; }
  };
  const inTickCooldown = (nowMono = monoNow()): boolean => lastTickMono !== null && nowMono - lastTickMono < FLOOR_COOLDOWN_MS;

  const setFooterStatus = (text: string) => {
    if (closed || !hasStatusUi(statusCtx)) return;
    try { statusCtx.ui.setStatus(STATUS_KEY, text); } catch {}
  };

  function enqueueStuckWork(snap: StatusSnapshot, statusKey: string, work: string, baseLine: string): void {
    if (parkInFlight) return;
    parkInFlight = true;
    const gen = statusGen, item = {
      subject: `autocontinue-stuck:${statusKey.replace(/\s+/g, ",")}`, category: "merge_hold", group: "autocontinue",
      title: `Auto-continue stuck after ${AUTOCONTINUE_MAX_STALLS} tries without progress: ${work}`,
      default: "hold", deadline: Math.floor(Date.now() / 1000) + 86_400, options: ["Hold and inspect", "Resume auto-continue"],
    };
    const child = execFile("python3", ["-c", DQ_ENQUEUE_PY, DECISION_QUEUE_MOD, JSON.stringify(item)],
      { timeout: STATUS_TIMEOUT_MS, maxBuffer: 64 * 1024 }, (err, stdout) => {
        if (dqChild === child) dqChild = undefined;
        parkInFlight = false;
        if (closed || gen !== statusGen) return;
        let st = ""; if (!err) { try { st = String(JSON.parse(String(stdout || "").trim())?.status || ""); } catch {} }
        const ok = st === "queued" || st === "duplicate" || st === "fallback";
        if (ok) parkedWork = statusKey;
        logAutoContinue(!ok
          ? { action: "park_failed", subject: item.subject, work, error: cleanText(String(err?.message || err || "invalid enqueue response")).slice(0, 120) }
          : { action: st === "fallback" ? "parked_fallback" : "parked", status: st, subject: item.subject, work, ready: readyWorkCount(snap), merges: snap.merges, stalls: noProgress });
        setFooterStatus(!ok ? `${baseLine} (auto-continue stopped: decision_queue failed)` : `${baseLine} (auto-continue parked${st === "fallback" ? " via fallback" : ""}: ${work})`);
      });
    dqChild = child;
  }
  function evaluateAutoContinue(snap: StatusSnapshot, baseLine: string, ctx: any, settleId: number, msgText: string): void {
    if (!wakeOn || settleId !== settleGen) { logAutoContinue({ action: "skip", reason: !wakeOn ? "wake_off" : "superseded" }); return; }
    let busy = false; try { busy = ctx?.isIdle?.() === false || ctx?.hasPendingMessages?.() === true; } catch { busy = true; }
    if (busy) { logAutoContinue({ action: "skip", reason: "busy_or_pending" }); return; }
    const ready = readyWorkCount(snap);
    if (ready <= 0) { resetAutoContinue(); logAutoContinue({ action: "skip", reason: "no_ready_work", ready: 0, merges: snap.merges }); return; }
    const statusKey = describeReadyWork(snap), work = [...extractWorkRefs(msgText), statusKey].join(" ");
    const progressed = prevContinue === null || ready < prevContinue.ready || snap.merges > prevContinue.merges;
    if (parkedWork === statusKey && !progressed) { logAutoContinue({ action: "skip", reason: "already_parked", ready, merges: snap.merges, work }); return; }
    let reason = "";
    if (progressed && continueTurns < AUTOCONTINUE_MAX_TURNS) {
      reason = prevContinue === null ? "ready_work" : "gate_pass"; prevContinue = { ready, merges: snap.merges }; noProgress = 0; parkedWork = "";
    } else {
      prevContinue = { ready, merges: snap.merges }; noProgress += 1;
      if (noProgress < AUTOCONTINUE_MAX_STALLS && continueTurns < AUTOCONTINUE_MAX_TURNS) reason = "gate_retry";
    }
    if (reason) {
      continueTurns += 1; logAutoContinue({ action: "continue", reason, ready, merges: snap.merges, stalls: noProgress, work });
      settleGen += 1; lastActivity = Date.now(); pi.sendUserMessage(CONTINUE_PROMPT); return;
    }
    logAutoContinue({ action: "skip", reason: "gate_cap_parked", ready, merges: snap.merges, stalls: noProgress, work });
    if (parkedWork !== statusKey) enqueueStuckWork(snap, statusKey, work, baseLine);
  }

  function evaluateFloorWake(snap: StatusSnapshot, baseLine: string, ctx: any, gen: number, turnGen: number): void {
    if (closed || !wakeOn || !FLOOR_WAKE_ON || gen !== statusGen || turnGen !== settleGen) {
      logFloorWake({ action: "skip", reason: !wakeOn ? "wake_off" : "superseded" });
      return;
    }
    if (isBusy(ctx)) { logFloorWake({ action: "skip", reason: "busy_or_pending" }); return; }
    const ready = readyWorkCount(snap);
    if (ready <= 0) { logFloorWake({ action: "skip", reason: "no_ready_work", ready: 0 }); return; }
    const nowMono = monoNow();
    if (inTickCooldown(nowMono)) {
      logFloorWake({ action: "skip", reason: "cooldown", ready, remaining_s: Math.ceil((FLOOR_COOLDOWN_MS - (nowMono - lastTickMono!)) / 1000) });
      return;
    }
    if (floorInFlight) return;
    floorInFlight = true;
    const child = execFile(T3MCP_BIN, ["call", "t3_thread_list", LIVE_THREADS_ARGS],
      { timeout: STATUS_TIMEOUT_MS, maxBuffer: 64 * 1024 }, (err, stdout) => {
        if (floorChild === child) floorChild = undefined;
        floorInFlight = false;
        if (closed || gen !== statusGen) return;
        if (!wakeOn || turnGen !== settleGen) { logFloorWake({ action: "skip", reason: !wakeOn ? "wake_off" : "superseded", ready }); return; }
        if (isBusy(ctx)) { logFloorWake({ action: "skip", reason: "busy_or_pending", ready }); return; }
        const live = err ? null : parseLiveThreadCount(String(stdout || ""));
        if (live === null) {
          const why = err ? ((err as any).killed ? "t3mcp timed out" : "t3mcp failed") : "t3mcp invalid json";
          setFooterStatus(`${baseLine} (no floor-wake: ${why})`);
          logFloorWake({ action: "skip", reason: "t3mcp_failed", detail: why, ready });
          return;
        }
        if (live >= FLOOR_MIN_LIVE) { logFloorWake({ action: "skip", reason: "above_floor", live, floor: FLOOR_MIN_LIVE, ready }); return; }
        const tsMono = monoNow();
        if (inTickCooldown(tsMono)) { logFloorWake({ action: "skip", reason: "cooldown", live, floor: FLOOR_MIN_LIVE, ready }); return; }
        const work = describeReadyWork(snap);
        lastActivity = Date.now(); lastTickMono = tsMono; settleGen += 1;
        logFloorWake({ action: "tick", reason: "below_floor", live, floor: FLOOR_MIN_LIVE, ready, work });
        pi.sendUserMessage(TICK_PROMPT);
      });
    floorChild = child;
  }

  function refreshStatus(ctx: any, force: boolean, settleId = 0, msgText = "", checkFloor = false): void {
    if (closed) return;
    if (hasStatusUi(ctx)) statusCtx = ctx;
    const checkContinue = settleId > 0;
    if (!checkContinue && !checkFloor && !hasStatusUi(statusCtx)) return;
    const now = Date.now();
    if (!force && lastStatusAt > 0 && now >= lastStatusAt && now - lastStatusAt < STATUS_MIN_MS) return;
    if (statusInFlight) {
      if (force) { statusPending = true; if (checkContinue) pendingContinue = { ctx, settleId, msgText }; }
      return;
    }
    statusInFlight = true;
    lastStatusAt = now;
    const gen = statusGen, floorTurnGen = settleGen;
    const child = execFile(STATUS_BIN, ["--json"], { timeout: STATUS_TIMEOUT_MS, maxBuffer: 64 * 1024 }, (err, stdout) => {
      if (statusChild === child) statusChild = undefined;
      if (closed || gen !== statusGen) return;
      statusInFlight = false;
      const rawOut = String(stdout || ""), snap = err ? null : parseStatusJson(rawOut);
      const line = snap ? formatStatusLine(snap) : (err ? "" : parseStatusLine(rawOut));
      if ((checkContinue || checkFloor) && !snap) {
        const why = err ? ((err as any).killed ? "status_line timed out" : "status_line failed") : "status_line invalid json";
        if (checkContinue) {
          setFooterStatus(`${lastStatus || "status unavailable"} (stale; no auto-continue: ${why})`);
          logAutoContinue({ action: "skip", reason: "status_line_failed", detail: why });
        } else if (!wakeOn || floorTurnGen !== settleGen || isBusy(ctx)) {
          setFooterStatus(lastStatus ? `${lastStatus} (stale)` : "status unavailable (stale)");
        } else {
          setFooterStatus(`${lastStatus || "status unavailable"} (stale; no floor-wake: ${why})`);
          logFloorWake({ action: "skip", reason: "status_line_failed", detail: why });
        }
      } else if (line) {
        lastStatus = line;
        setFooterStatus(line);
        if (checkContinue && snap) evaluateAutoContinue(snap, line, ctx, settleId, msgText);
        else if (checkFloor && snap) evaluateFloorWake(snap, line, ctx, gen, floorTurnGen);
      } else {
        setFooterStatus(lastStatus ? `${lastStatus} (stale)` : "status unavailable (stale)");
      }
      if (statusPending) {
        const pc = pendingContinue; statusPending = false; pendingContinue = undefined;
        refreshStatus(pc?.ctx || statusCtx, true, pc && pc.settleId === settleGen ? pc.settleId : 0, pc?.msgText || "");
      }
    });
    statusChild = child;
  }

  pi.on("agent_settled", async (event: any, ctx: any) => {
    touch(event, ctx);
    if ((!ctx?.mode || ctx.mode === "tui") && reloadIfChanged()) return;
    if (!wakeOn || !AUTOCONTINUE_ON || (ctx?.mode && ctx.mode !== "tui")) { refreshStatus(ctx, true); return; }
    const msgText = lastAssistantText || assistantText(event?.lastMessage || event?.message);
    const askKind = detectIrreversibleAsk(msgText);
    if (askKind) { resetAutoContinue(); logAutoContinue({ action: "skip", reason: "irreversible_ask", kind: askKind }); refreshStatus(ctx, true); return; }
    refreshStatus(ctx, true, ++settleGen, msgText);
  });

  function arm() {
    clearInterval(timer);
    timer = setInterval(() => {
      if (closed || !ctxRef || isBusy(ctxRef)) return;
      if (wakeOn && reloadIfChanged()) return;
      const wantFloor = wakeOn && FLOOR_WAKE_ON && (!ctxRef.mode || ctxRef.mode === "tui" || ctxRef.mode === "rpc");
      if (wantFloor) {
        refreshStatus(ctxRef, false, 0, "", true);
        return;
      }
      refreshStatus(ctxRef, false);
      if (!wakeOn || Date.now() - lastActivity < WAKE_MIN * 60_000 || inTickCooldown()) return;
      lastActivity = Date.now(); lastTickMono = monoNow(); settleGen += 1;
      pi.sendUserMessage(TICK_PROMPT);
    }, 60_000);
    timer.unref?.();
  }
  pi.on("session_start", (_e: any, ctx: any) => {
    closed = false;
    refreshStatus(ctx || ctxRef, true);
    arm();
    try { if (!pi.getSessionName?.()) pi.setSessionName("Pi - Coordinator"); } catch {}
  });
  pi.on("session_shutdown", () => {
    closed = true;
    statusGen += 1;
    statusInFlight = false;
    statusPending = false;
    statusCtx = undefined;
    clearInterval(timer);
    statusChild?.kill();
    statusChild = undefined;
    floorInFlight = false; floorChild?.kill(); floorChild = undefined; lastTickMono = null;
    settleGen += 1; pendingContinue = undefined; parkInFlight = false; resetAutoContinue();
    dqChild?.kill(); dqChild = undefined;
  });

  pi.registerCommand("tick", {
    description: "Run one coordinator tick now",
    handler: async () => { lastActivity = Date.now(); lastTickMono = monoNow(); settleGen += 1; resetAutoContinue(); pi.sendUserMessage(TICK_PROMPT); },
  });
  pi.registerCommand("wake", {
    description: "Auto-wake: /wake on | off | status",
    handler: async (args: string, ctx: any) => {
      const a = (args || "").trim();
      if (a === "on") wakeOn = true;
      if (a === "off") { wakeOn = false; settleGen += 1; resetAutoContinue(); }
      ctx.ui.notify(`auto-wake ${wakeOn ? "on" : "off"}, every ${WAKE_MIN} min when idle`, "info");
    },
  });
}

export { checkBash, checkWrite, parseDecisionApprovals };
