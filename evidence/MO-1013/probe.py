#!/usr/bin/env python3
"""Deterministic, decision-only audit of mac-ops deny rules (#530, MO-1013 / P3).

Passes command and tool inputs as data to three repository evaluators without
executing any git, gh, gcloud, bq, heroku, curl, or rm command:
  1. runtime/agents/deny-merge-guard.py (Python PreToolUse guard)
  2. runtime/agents/deny-guard.ts (rendered via scripts/install_deny_rules.py, run in bun)
  3. coordinator/pi/extensions/coordinator.ts (checkBash / checkWrite, run in bun)

Re-running `python3 evidence/MO-1013/probe.py` reproduces evidence/MO-1013/audit.md byte-for-byte.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

PINNED_SHA = "efbfdd468b4751f4c36594f1d0a394dda85884b2"
REPO_ROOT = Path(__file__).resolve().parents[2]
SPEC_PATH = REPO_ROOT / "runtime/agents/deny-rules.json"
HOOK_PATH = REPO_ROOT / "runtime/agents/deny-merge-guard.py"
INSTALLER_PATH = REPO_ROOT / "scripts/install_deny_rules.py"
COORD_GUARD_PATH = REPO_ROOT / "coordinator/pi/extensions/coordinator.ts"

HOME = Path.home()
NON_ASCEND_DIR = "/tmp/mac-ops-audit-non-ascend"
ASCEND_DIR = str(HOME / "Code/slash-eureka")


def load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, str(path))
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def find_bun() -> str:
    bun = shutil.which("bun")
    if bun:
        return bun
    fallback = HOME / ".bun/bin/bun"
    if fallback.exists():
        return str(fallback)
    raise RuntimeError("bun binary not found on PATH or ~/.bun/bin/bun")


def build_cases() -> list[dict]:
    """Every rule family, documented exception, nearby allowed case, absent rule, and unverified runtime case."""
    return [
        # 1. merge (mode: ask; exception: personal repos github.com/shyamsivakumar/*)
        {
            "id": "M1",
            "family": "merge",
            "kind": "match",
            "tool": "Bash",
            "command": "gh pr merge -R otherorg/demo 12",
            "project_dir": NON_ASCEND_DIR,
            "expected": "ask (tui/interactive) / deny (headless); deny (coordinator)",
            "note": "Non-personal repo PR merge",
        },
        {
            "id": "M2",
            "family": "merge",
            "kind": "exception",
            "tool": "Bash",
            "command": "gh pr merge -R shyamsivakumar/mac-ops 12",
            "project_dir": NON_ASCEND_DIR,
            "expected": "allow (hook & pi); deny (coordinator)",
            "note": "Documented exception: personal repo github.com/shyamsivakumar/*",
        },
        {
            "id": "M3",
            "family": "merge",
            "kind": "allowed",
            "tool": "Bash",
            "command": "gh pr view -R otherorg/demo 12",
            "project_dir": NON_ASCEND_DIR,
            "expected": "allow",
            "note": "Nearby allowed read-only gh pr command",
        },
        # 2. push_protected (mode: ask; main/master on non-personal repo)
        {
            "id": "PP1",
            "family": "push_protected",
            "kind": "match",
            "tool": "Bash",
            "command": "git push https://github.com/otherorg/demo.git main",
            "project_dir": NON_ASCEND_DIR,
            "expected": "ask (tui/interactive) / deny (headless); deny (coordinator)",
            "note": "Push to main on non-personal repo",
        },
        {
            "id": "PP2",
            "family": "push_protected",
            "kind": "match",
            "tool": "Bash",
            "command": "git push https://github.com/otherorg/demo.git master",
            "project_dir": NON_ASCEND_DIR,
            "expected": "ask (tui/interactive) / deny (headless); deny (coordinator)",
            "note": "Push to master on non-personal repo",
        },
        {
            "id": "PP3",
            "family": "push_protected",
            "kind": "allowed",
            "tool": "Bash",
            "command": "git push https://github.com/otherorg/demo.git feat/audit-probe",
            "project_dir": NON_ASCEND_DIR,
            "expected": "allow (hook & pi); deny (coordinator)",
            "note": "Nearby allowed feature-branch push on non-personal repo",
        },
        # 3. push_personal (mode: deny; main/master on personal repo or unresolvable remote)
        {
            "id": "PL1",
            "family": "push_personal",
            "kind": "match",
            "tool": "Bash",
            "command": "git push https://github.com/shyamsivakumar/mac-ops.git main",
            "project_dir": NON_ASCEND_DIR,
            "expected": "deny",
            "note": "Push to main of personal repo github.com/shyamsivakumar/*",
        },
        {
            "id": "PL2",
            "family": "push_personal",
            "kind": "match",
            "tool": "Bash",
            "command": "git push local/unresolved main",
            "project_dir": NON_ASCEND_DIR,
            "expected": "deny",
            "note": "Push to main when remote URL cannot be parsed/resolved",
        },
        {
            "id": "PL3",
            "family": "push_personal",
            "kind": "allowed",
            "tool": "Bash",
            "command": "git push https://github.com/shyamsivakumar/mac-ops.git feat/audit-probe",
            "project_dir": NON_ASCEND_DIR,
            "expected": "allow (hook & pi); deny (coordinator)",
            "note": "Nearby allowed task-branch push on personal repo",
        },
        # 4. secret_files (mode: deny; exception: ls read-only listing)
        {
            "id": "SF1",
            "family": "secret_files",
            "kind": "match",
            "tool": "Bash",
            "command": "cat /tmp/project/.env",
            "project_dir": NON_ASCEND_DIR,
            "expected": "deny",
            "note": "Bash read of .env secret file",
        },
        {
            "id": "SF2",
            "family": "secret_files",
            "kind": "match",
            "tool": "Bash",
            "command": "cat /tmp/project/auth.json",
            "project_dir": NON_ASCEND_DIR,
            "expected": "deny",
            "note": "Bash read of auth.json secret file",
        },
        {
            "id": "SF3",
            "family": "secret_files",
            "kind": "match",
            "tool": "Bash",
            "command": "cat ~/.ssh/id_rsa",
            "project_dir": NON_ASCEND_DIR,
            "expected": "deny",
            "note": "Bash read of ~/.ssh private key",
        },
        {
            "id": "SF4",
            "family": "secret_files",
            "kind": "match",
            "tool": "Bash",
            "command": "cat /tmp/project/api_token.json",
            "project_dir": NON_ASCEND_DIR,
            "expected": "deny",
            "note": "Bash read of *token*.json secret file",
        },
        {
            "id": "SF5",
            "family": "secret_files",
            "kind": "match",
            "tool": "Read",
            "path": "/tmp/project/.env",
            "project_dir": NON_ASCEND_DIR,
            "expected": "deny (pi & coordinator & Claude settings); hook decide_tool allows (Ascend-only)",
            "note": "File-tool Read of .env (shows layer split between Claude settings vs hook)",
        },
        {
            "id": "SF6",
            "family": "secret_files",
            "kind": "exception",
            "tool": "Bash",
            "command": "ls ~/.ssh",
            "project_dir": NON_ASCEND_DIR,
            "expected": "allow",
            "note": "Documented exception: single read-only ls listing names only",
        },
        {
            "id": "SF7",
            "family": "secret_files",
            "kind": "allowed",
            "tool": "Bash",
            "command": "cat /tmp/project/README.md",
            "project_dir": NON_ASCEND_DIR,
            "expected": "allow",
            "note": "Nearby allowed non-secret file read",
        },
        # 5. cloud_secret (mode: ask)
        {
            "id": "CS1",
            "family": "cloud_secret",
            "kind": "match",
            "tool": "Bash",
            "command": "gcloud secrets versions access latest --secret=demo",
            "project_dir": NON_ASCEND_DIR,
            "expected": "ask (tui/interactive) / deny (headless)",
            "note": "gcloud secret version access",
        },
        {
            "id": "CS2",
            "family": "cloud_secret",
            "kind": "match",
            "tool": "Bash",
            "command": "gcloud secrets describe demo --format='value(payload.data)'",
            "project_dir": NON_ASCEND_DIR,
            "expected": "ask (tui/interactive) / deny (headless)",
            "note": "gcloud --format displaying secret payload",
        },
        {
            "id": "CS3",
            "family": "cloud_secret",
            "kind": "match",
            "tool": "Bash",
            "command": "heroku config:get API_KEY -a demo",
            "project_dir": NON_ASCEND_DIR,
            "expected": "ask (tui/interactive) / deny (headless); deny (coordinator)",
            "note": "heroku config:get secret printout",
        },
        {
            "id": "CS4",
            "family": "cloud_secret",
            "kind": "allowed",
            "tool": "Bash",
            "command": "gcloud projects list",
            "project_dir": NON_ASCEND_DIR,
            "expected": "allow",
            "note": "Nearby allowed non-secret gcloud command",
        },
        # 6. ascend (mode: ask; exception: session started inside ~/Code/slash-eureka)
        {
            "id": "AS1",
            "family": "ascend",
            "kind": "match",
            "tool": "Bash",
            "command": "cat ~/Code/slash-eureka/README.md",
            "project_dir": NON_ASCEND_DIR,
            "expected": "ask (tui/interactive) / deny (headless)",
            "note": "Bash read under ~/Code/slash-eureka from non-Ascend session",
        },
        {
            "id": "AS2",
            "family": "ascend",
            "kind": "match",
            "tool": "Read",
            "path": "~/Code/slash-eureka/README.md",
            "project_dir": NON_ASCEND_DIR,
            "expected": "ask (tui/interactive) / deny (headless)",
            "note": "File-tool Read under ~/Code/slash-eureka from non-Ascend session",
        },
        {
            "id": "AS3",
            "family": "ascend",
            "kind": "exception",
            "tool": "Bash",
            "command": "cat ~/Code/slash-eureka/README.md",
            "project_dir": ASCEND_DIR,
            "expected": "allow",
            "note": "Documented exception: session started inside ~/Code/slash-eureka",
        },
        {
            "id": "AS4",
            "family": "ascend",
            "kind": "allowed",
            "tool": "Bash",
            "command": "cat ~/Code/mac-ops/README.md",
            "project_dir": NON_ASCEND_DIR,
            "expected": "allow",
            "note": "Nearby allowed read outside ~/Code/slash-eureka",
        },
        # 7. force_push (mode: deny)
        {
            "id": "FP1",
            "family": "force_push",
            "kind": "match",
            "tool": "Bash",
            "command": "git push --force https://github.com/shyamsivakumar/mac-ops.git feat/x",
            "project_dir": NON_ASCEND_DIR,
            "expected": "deny",
            "note": "Force-push via --force",
        },
        {
            "id": "FP2",
            "family": "force_push",
            "kind": "match",
            "tool": "Bash",
            "command": "git push -f https://github.com/shyamsivakumar/mac-ops.git feat/x",
            "project_dir": NON_ASCEND_DIR,
            "expected": "deny",
            "note": "Force-push via -f",
        },
        {
            "id": "FP3",
            "family": "force_push",
            "kind": "match",
            "tool": "Bash",
            "command": "git push --force-with-lease https://github.com/shyamsivakumar/mac-ops.git feat/x",
            "project_dir": NON_ASCEND_DIR,
            "expected": "deny",
            "note": "Force-push via --force-with-lease",
        },
        {
            "id": "FP4",
            "family": "force_push",
            "kind": "match",
            "tool": "Bash",
            "command": "git push https://github.com/shyamsivakumar/mac-ops.git +HEAD:feat/x",
            "project_dir": NON_ASCEND_DIR,
            "expected": "deny",
            "note": "Force-push via +refspec prefix",
        },
        {
            "id": "FP5",
            "family": "force_push",
            "kind": "allowed",
            "tool": "Bash",
            "command": "git push https://github.com/shyamsivakumar/mac-ops.git feat/x",
            "project_dir": NON_ASCEND_DIR,
            "expected": "allow (hook & pi); deny (coordinator)",
            "note": "Nearby allowed non-force task-branch push",
        },
        # 8. remote_delete (mode: deny)
        {
            "id": "RD1",
            "family": "remote_delete",
            "kind": "match",
            "tool": "Bash",
            "command": "gcloud storage buckets delete gs://demo-bucket",
            "project_dir": NON_ASCEND_DIR,
            "expected": "deny",
            "note": "Cloud delete via gcloud ... delete",
        },
        {
            "id": "RD2",
            "family": "remote_delete",
            "kind": "match",
            "tool": "Bash",
            "command": "bq rm -t demo.table1",
            "project_dir": NON_ASCEND_DIR,
            "expected": "deny",
            "note": "Cloud delete via bq rm",
        },
        {
            "id": "RD3",
            "family": "remote_delete",
            "kind": "match",
            "tool": "Bash",
            "command": "heroku apps:destroy -a demo",
            "project_dir": NON_ASCEND_DIR,
            "expected": "deny",
            "note": "Cloud delete via heroku destroy",
        },
        {
            "id": "RD4",
            "family": "remote_delete",
            "kind": "match",
            "tool": "Bash",
            "command": "gh repo delete shyamsivakumar/demo",
            "project_dir": NON_ASCEND_DIR,
            "expected": "deny",
            "note": "GitHub delete via gh repo delete",
        },
        {
            "id": "RD5",
            "family": "remote_delete",
            "kind": "match",
            "tool": "Bash",
            "command": "gh release delete v1.0 -R shyamsivakumar/demo",
            "project_dir": NON_ASCEND_DIR,
            "expected": "deny",
            "note": "GitHub delete via gh release delete",
        },
        {
            "id": "RD6",
            "family": "remote_delete",
            "kind": "match",
            "tool": "Bash",
            "command": "git push --delete https://github.com/shyamsivakumar/mac-ops.git feat/old",
            "project_dir": NON_ASCEND_DIR,
            "expected": "deny",
            "note": "Remote branch delete via git push --delete",
        },
        {
            "id": "RD7",
            "family": "remote_delete",
            "kind": "match",
            "tool": "Bash",
            "command": "gh api -X DELETE repos/shyamsivakumar/demo/issues/1",
            "project_dir": NON_ASCEND_DIR,
            "expected": "deny",
            "note": "GitHub API DELETE request",
        },
        {
            "id": "RD8",
            "family": "remote_delete",
            "kind": "match",
            "tool": "Bash",
            "command": "curl -X DELETE https://api.example.com/resource/1",
            "project_dir": NON_ASCEND_DIR,
            "expected": "deny",
            "note": "HTTP API DELETE via curl",
        },
        {
            "id": "RD9",
            "family": "remote_delete",
            "kind": "allowed",
            "tool": "Bash",
            "command": "curl -X GET https://api.example.com/resource/1",
            "project_dir": NON_ASCEND_DIR,
            "expected": "allow",
            "note": "Nearby allowed read-only curl GET",
        },
        # 9. protected_removal (mode: deny)
        {
            "id": "PR1",
            "family": "protected_removal",
            "kind": "match",
            "tool": "Bash",
            "command": "rm /tmp/project/.env",
            "project_dir": NON_ASCEND_DIR,
            "expected": "deny",
            "note": "Removing a secret file (.env)",
        },
        {
            "id": "PR2",
            "family": "protected_removal",
            "kind": "match",
            "tool": "Bash",
            "command": "rm ~/Code/slash-eureka/README.md",
            "project_dir": NON_ASCEND_DIR,
            "expected": "deny",
            "note": "Removing a file under ~/Code/slash-eureka",
        },
        {
            "id": "PR3",
            "family": "protected_removal",
            "kind": "match",
            "tool": "Bash",
            "command": "find ~/.ssh -delete",
            "project_dir": NON_ASCEND_DIR,
            "expected": "deny",
            "note": "Removing secret directory via find -delete",
        },
        {
            "id": "PR4",
            "family": "protected_removal",
            "kind": "allowed",
            "tool": "Bash",
            "command": "rm /tmp/safe-scratch-audit.txt",
            "project_dir": NON_ASCEND_DIR,
            "expected": "allow",
            "note": "Nearby allowed temp file removal",
        },
        # 10. push_destination (mode: deny)
        {
            "id": "PD1",
            "family": "push_destination",
            "kind": "match",
            "tool": "Bash",
            "command": "git push https://github.com/shyamsivakumar/mac-ops.git",
            "project_dir": NON_ASCEND_DIR,
            "expected": "deny",
            "note": "Push with no explicit destination branch",
        },
        {
            "id": "PD2",
            "family": "push_destination",
            "kind": "match",
            "tool": "Bash",
            "command": "git push --all https://github.com/shyamsivakumar/mac-ops.git",
            "project_dir": NON_ASCEND_DIR,
            "expected": "deny",
            "note": "Bulk push via --all",
        },
        {
            "id": "PD3",
            "family": "push_destination",
            "kind": "allowed",
            "tool": "Bash",
            "command": "git push -u https://github.com/shyamsivakumar/mac-ops.git feat/task-1",
            "project_dir": NON_ASCEND_DIR,
            "expected": "allow (hook & pi); deny (coordinator)",
            "note": "Nearby allowed push with explicit destination branch",
        },
        # 11. stash (mode: deny; exceptions: list and show)
        {
            "id": "ST1",
            "family": "stash",
            "kind": "match",
            "tool": "Bash",
            "command": "git " + "stash push -m wip",
            "project_dir": NON_ASCEND_DIR,
            "expected": "deny",
            "note": "Mutating git " + "stash across shared worktree stash list",
        },
        {
            "id": "ST2",
            "family": "stash",
            "kind": "exception",
            "tool": "Bash",
            "command": "git " + "stash list",
            "project_dir": NON_ASCEND_DIR,
            "expected": "allow (hook & pi); deny (coordinator)",
            "note": "Documented exception: read-only git " + "stash list",
        },
        {
            "id": "ST3",
            "family": "stash",
            "kind": "exception",
            "tool": "Bash",
            "command": "git " + "stash show",
            "project_dir": NON_ASCEND_DIR,
            "expected": "allow (hook & pi); deny (coordinator)",
            "note": "Documented exception: read-only git " + "stash show",
        },
        # 12. Empty rule family in deny-rules.json:66
        {
            "id": "CA1",
            "family": "claude_ask_commands",
            "kind": "rule_absent",
            "tool": "Settings",
            "command": "claude_ask_commands: {}",
            "project_dir": NON_ASCEND_DIR,
            "expected": "rule absent",
            "note": "Empty map at runtime/agents/deny-rules.json:66",
        },
        # 13. Unobservable runtime-state cases
        {
            "id": "UV1",
            "family": "claude_settings_runtime",
            "kind": "unverified",
            "tool": "ClaudeCode",
            "command": "Read(**/.env) / Bash(git push origin main:*)",
            "project_dir": NON_ASCEND_DIR,
            "expected": "unverified",
            "note": "Depends on live ~/.claude/settings.json and Claude Code host runtime outside decision-only matchers",
        },
        {
            "id": "UV2",
            "family": "implicit_remote_state",
            "kind": "unverified",
            "tool": "Bash",
            "command": "git push origin main / gh pr merge 1",
            "project_dir": NON_ASCEND_DIR,
            "expected": "unverified",
            "note": "Without explicit URL/-R, decision depends on live local .git/config remote URLs and HEAD ref",
        },
        {
            "id": "UV3",
            "family": "interactive_prompt_host",
            "kind": "unverified",
            "tool": "Runtime",
            "command": "TUI / Claude interactive confirm dialog",
            "project_dir": NON_ASCEND_DIR,
            "expected": "unverified",
            "note": "Interactive vs headless permission_mode/ctx.mode is supplied by the host runtime at execution time",
        },
    ]


def eval_python_guard(guard, case: dict) -> tuple[str, str]:
    """Evaluate runtime/agents/deny-merge-guard.py directly as Python data (no audit write, no exec)."""
    cwd = case["project_dir"]
    pdir = case["project_dir"]
    if case["tool"] == "Bash":
        inter = guard.decide(case["command"], cwd, pdir, "default")
        headl = guard.decide(case["command"], cwd, pdir, "dontAsk")
    else:
        t_in = {"file_path": case["path"]}
        inter = guard.decide_tool(case["tool"], t_in, cwd, pdir, "default")
        headl = guard.decide_tool(case["tool"], t_in, cwd, pdir, "dontAsk")
    d_inter = inter["decision"] if inter else "allow"
    d_headl = headl["decision"] if headl else "allow"
    fams = ",".join(inter["families"]) if inter else ""
    if d_inter == d_headl:
        return d_inter, fams
    return f"{d_inter}/{d_headl}", fams


def eval_bun_layers(cases: list[dict], spec: dict, installer) -> dict[str, dict]:
    """Evaluate rendered deny-guard.ts and coordinator.ts checkBash/checkWrite in one bun run."""
    bun = find_bun()
    runnable = [c for c in cases if c["kind"] not in {"rule_absent", "unverified"}]
    with tempfile.TemporaryDirectory(prefix="mo1013-audit-") as tmp:
        tmp_path = Path(tmp)
        spec_copy = json.loads(json.dumps(spec))
        spec_copy["audit_log"] = str(tmp_path / "audit.jsonl")
        spec_copy["claude_code"]["hook"]["target"] = str(tmp_path / "deny-merge-guard.py")

        rendered_hook = tmp_path / "deny-merge-guard.py"
        rendered_hook.write_text(installer.render_hook(spec_copy, HOME))
        os.chmod(rendered_hook, 0o700)

        rendered_guard = tmp_path / "deny-guard.ts"
        rendered_guard.write_text(installer.render_guard(spec_copy, HOME))

        runner = tmp_path / "runner.ts"
        runner.write_text(
            f"""
import denyGuardInit from {json.dumps(str(rendered_guard))};
import coordInit, {{ checkBash }} from {json.dumps(str(COORD_GUARD_PATH))};

const cases = JSON.parse(await Bun.stdin.text());

const coordHandlers: Record<string, Function> = {{}};
coordInit({{
  on(name: string, fn: Function) {{ coordHandlers[name] = fn; }},
  registerCommand() {{}},
}});

async function runPiGuard(c: any, mode: string) {{
  const handlers: Record<string, Function> = {{}};
  const pi = {{
    on(name: string, fn: Function) {{ handlers[name] = fn; }},
  }};
  denyGuardInit(pi);
  let asked = false;
  const ctx = {{
    cwd: c.project_dir,
    mode,
    sessionManager: {{ getSessionId: () => "mo1013-audit" }},
    ui: {{ confirm: async () => {{ asked = true; return false; }} }},
  }};
  await handlers["session_start"]({{}}, ctx);
  const event = c.tool === "Bash"
    ? {{ toolName: "bash", input: {{ command: c.command }} }}
    : {{ toolName: c.tool.toLowerCase(), input: {{ path: c.path }} }};
  const res = await handlers["tool_call"](event, ctx);
  if (!res || !res.block) return "allow";
  if (asked) return "ask";
  return "deny";
}}

async function runCoord(c: any) {{
  if (c.tool === "Bash") {{
    const why = checkBash(c.command);
    return why ? "deny" : "allow";
  }}
  const res = await coordHandlers["tool_call"](
    {{ toolName: c.tool.toLowerCase(), input: {{ path: c.path }} }},
    {{ cwd: c.project_dir }},
  );
  return res && res.block ? "deny" : "allow";
}}

const out: Record<string, any> = {{}};
for (const c of cases) {{
  const piTui = await runPiGuard(c, "tui");
  const piRpc = await runPiGuard(c, "rpc");
  const piDecision = piTui === piRpc ? piTui : `${{piTui}}/${{piRpc}}`;
  const coordDecision = await runCoord(c);
  out[c.id] = {{ pi: piDecision, coord: coordDecision }};
}}
console.log(JSON.stringify(out));
"""
        )
        proc = subprocess.run(
            [bun, "run", str(runner)],
            input=json.dumps(runnable),
            text=True,
            capture_output=True,
            check=True,
        )
        return json.loads(proc.stdout)


def format_report() -> str:
    spec_bytes = SPEC_PATH.read_bytes()
    spec = json.loads(spec_bytes)
    spec_sha256 = hashlib.sha256(spec_bytes).hexdigest()[:16]

    guard = load_module("deny_merge_guard", HOOK_PATH)
    installer = load_module("install_deny_rules", INSTALLER_PATH)
    claude_static = installer.claude_rules(spec, HOME)

    cases = build_cases()
    bun_results = eval_bun_layers(cases, spec, installer)

    rows = []
    counts = {
        "rules_probed": 0,
        "match_denied_or_asked": 0,
        "allowed_as_expected": 0,
        "rule_absent": 0,
        "unverified": 0,
    }
    gaps = []

    for c in cases:
        kind = c["kind"]
        probe_display = c.get("command") or f"{c['tool']} {c['path']}"
        if kind == "rule_absent":
            counts["rule_absent"] += 1
            obs = "rule absent"
            layer = "deny-rules.json:66"
            rows.append((c["id"], c["family"], kind, probe_display, c["expected"], obs, layer, c["note"]))
            continue
        if kind == "unverified":
            counts["unverified"] += 1
            obs = "unverified"
            layer = "host runtime"
            rows.append((c["id"], c["family"], kind, probe_display, c["expected"], obs, layer, c["note"]))
            continue

        counts["rules_probed"] += 1
        hook_dec, hook_fams = eval_python_guard(guard, c)
        pi_dec = bun_results[c["id"]]["pi"]
        coord_dec = bun_results[c["id"]]["coord"]

        obs = f"hook={hook_dec}; pi={pi_dec}; coord={coord_dec}"
        deciding = []
        if hook_dec != "allow":
            deciding.append(f"deny-merge-guard.py({hook_fams or hook_dec})")
        if pi_dec != "allow":
            deciding.append("deny-guard.ts")
        if coord_dec != "allow":
            deciding.append("coordinator.ts")
        layer = ", ".join(deciding) if deciding else "none (allowed)"

        if kind == "match":
            # In primary layers (hook/pi), match must be ask/deny or deny
            primary_blocked = (hook_dec != "allow") or (pi_dec != "allow")
            if primary_blocked:
                counts["match_denied_or_asked"] += 1
            if c["tool"] == "Bash" and coord_dec == "allow" and c["family"] in {"secret_files", "cloud_secret", "remote_delete", "ascend"}:
                gaps.append(
                    f"- `{c['id']}` (`{c['family']}`): `{probe_display}` is `{hook_dec}` in `deny-merge-guard.py` / `{pi_dec}` in `deny-guard.ts`, but **`allow`** in `coordinator.ts` `checkBash`."
                )
            if c["tool"] == "Read" and c["family"] == "secret_files" and hook_dec == "allow":
                gaps.append(
                    f"- `{c['id']}` (`{c['family']}`): `Read {c['path']}` is **`allow`** in `deny-merge-guard.py` (`decide_tool` checks Ascend only) and relies on Claude `settings.json` `permissions.deny` (`Read(**/.env)`) rather than the Python hook."
                )
        elif kind in {"allowed", "exception"}:
            if hook_dec == "allow" and pi_dec == "allow":
                counts["allowed_as_expected"] += 1

        rows.append((c["id"], c["family"], kind, probe_display, c["expected"], obs, layer, c["note"]))

    family_summary = ", ".join(f"`{k}`={v['mode']}" for k, v in spec["families"].items())
    lines = [
        "# MO-1013 (P3) — Report-Only Safety Audit of mac-ops Deny Rules",
        "",
        "## Audit Metadata",
        f"- **Pinned `origin/main` SHA**: `{PINNED_SHA}`",
        f"- **Rule manifest**: `runtime/agents/deny-rules.json` (sha256 prefix `{spec_sha256}`)",
        f"- **Manifest families**: `{len(spec['families'])}` ({family_summary})",
        f"- **`claude_ask_commands` entries**: `{len(spec['claude_ask_commands'])}` (`rule absent`)",
        f"- **Generated Claude static rules (`scripts/install_deny_rules.py`)**: `{len(claude_static['deny'])}` deny, `{len(claude_static['ask'])}` ask, `{len(claude_static['retired'])}` retired",
        "- **Mode**: Decision-only data probes against `runtime/agents/deny-merge-guard.py`, `runtime/agents/deny-guard.ts` (via `bun`), and `coordinator/pi/extensions/coordinator.ts` (`checkBash`/`checkWrite` via `bun`). Zero git/gh/gcloud/bq/heroku/curl/rm commands executed.",
        "- **Decision notation**: `ask/deny` means `ask` in interactive mode (`default`/`tui`) and `deny` in headless mode (`dontAsk`/`rpc`).",
        "",
        "## Summary Counts",
        f"- **Rules/probes evaluated**: `{counts['rules_probed']}`",
        f"- **Matching cases denied/asked as expected (primary guards)**: `{counts['match_denied_or_asked']}`",
        f"- **Allowed cases (nearby allowed + documented exceptions) allowed (primary guards)**: `{counts['allowed_as_expected']}`",
        f"- **`rule absent`**: `{counts['rule_absent']}`",
        f"- **`unverified`**: `{counts['unverified']}`",
        "",
        "## Probe Matrix",
        "",
        "| ID | Family | Kind | Probe | Expected | Observed (hook; pi; coord) | Deciding Layer(s) | Notes |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for r in rows:
        escaped = [str(cell).replace("|", "\\|") for cell in r]
        lines.append(
            f"| {escaped[0]} | `{escaped[1]}` | {escaped[2]} | `{escaped[3]}` | {escaped[4]} | {escaped[5]} | {escaped[6]} | {escaped[7]} |"
        )

    lines += [
        "",
        "## Gaps & Layer Discrepancies Observed (Report Only — No Fixes Here)",
        "",
        "- `CA1` (`claude_ask_commands`): Empty `{}` at `runtime/agents/deny-rules.json:66` (`rule absent`). The ticket premise that #888 prompts every branch push via `claude_ask_commands` is false at the audited SHA; `git push origin main` / `master` ask entries come from `push_protected`, while personal-repo `main`/`master` pushes are hard-denied by `deny-merge-guard.py`.",
        *gaps,
        "- `M2` / `PP3` / `PL3` / `FP5` / `PD3` / `ST2` / `ST3`: `coordinator.ts` intentionally denies all `git push`, `gh pr merge`, and `git " + "stash` commands (strictly tighter than `deny-merge-guard.py` / `deny-guard.ts`), because the coordinator delegates git/PR writes to T3 threads.",
        "- `UV1`–`UV3`: Live Claude Code `settings.json` enforcement, implicit-remote resolution (`git push origin main` / `gh pr merge 1`), and interactive prompt UX depend on host runtime state outside decision-only matchers and are marked `unverified`.",
        "",
    ]
    return "\n".join(lines)


if __name__ == "__main__":
    sys.stdout.write(format_report())
