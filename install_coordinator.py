#!/usr/bin/env python3
"""Install the coordinator (queue, ticket CLI, launchd jobs, config, Herdr mods) from the mac-ops checkout."""

from __future__ import annotations

import argparse
import contextlib
import fnmatch
import hashlib
import importlib.util
import json
import os
import plistlib
import pwd
import re
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path
from unittest import mock
from xml.parsers.expat import ExpatError
from xml.sax.saxutils import escape

RECEIPT_NAME = "coordinator-installation.json"
ATOMIC_FLAG, FLAG_OFF, BIN_RELEASES = "MAC_OPS_ATOMIC_INSTALL", frozenset({"0", "false", "no", "off"}), ".local/lib/coordinator"
HOME_TOKEN = "@HOME@"
CONFIG_FILES = ("AGENT-RULES.md", "hooks.json", "agents/code-reviewer.md", "tickets.json", "factory.json")
LOCAL_CONFIG_FILES = ("tickets.json",)
MODS_DIR = ".config/herdr-app/mods"
WORKTREE_SCAN_DIR = "scripts/worktree-cleaner"
M1_HEALTH_SCRIPT = "scripts/emit_m1_health.py"
TASK_ROUTER = ".pi/agent/extensions/task-router.ts"
ROUTE_LEVELS = {
    "quick": "low",
    "chore": "medium",
    "standard": "medium",
    "ui": "medium",
    "research": "medium",
    "rca": "high",
    "risky": "high",
    "design": "high",
    "hard": "xhigh",
}
ROUTES_COMMENT = (
    "// Generated from coordinator/models.json in mac-ops by install_coordinator.py."
    " Do not edit by hand.\n"
)
ROUTES_END = "// End generated\n"
ROUTES_BLOCK = re.compile(
    r"(?:// Generated from[^\n]*\n)?const ROUTES: Record<string, string\[\]> = \{.*?\n\};\n"
    r"(?:const SHARED_IDENTITIES.*?// End generated\n)?",
    re.DOTALL,
)
SHARED_BLOCKS = """const SHARED_BLOCKS_PATH = join(process.env.COORDQ_DIR ?? join(homedir(), "Code", "coordinator", "queue"), "providers-blocked.json");

function sharedBlocked(): Set<string> {
	if (!existsSync(SHARED_BLOCKS_PATH)) return new Set();
	const blocked = JSON.parse(readFileSync(SHARED_BLOCKS_PATH, "utf8")).blocked;
	if (typeof blocked !== "object" || blocked === null || Array.isArray(blocked)) throw new Error(`${SHARED_BLOCKS_PATH} must hold a blocked object`);
	const now = Date.now() / 1000;
	return new Set(Object.entries(blocked).filter(([, e]: [string, any]) => !(e?.cooldown === true && Number.isFinite(e?.expires_at) && e.expires_at <= now)).map(([key]) => key));
}

const SHARED_LOCK_SCRIPT = [
	"import fcntl, json, math, os, sys, tempfile, time",
	"path, key, reason, quota_exp = sys.argv[1:5]",
	"now = int(time.time())",
	"with open(path + '.lock', 'w') as lf:",
	"    fcntl.flock(lf, fcntl.LOCK_EX)",
	"    data = json.load(open(path)) if os.path.exists(path) else {'blocked': {}}",
	"    blocked = data.get('blocked') if isinstance(data, dict) else None",
	"    if not isinstance(blocked, dict): sys.exit(0)",
	"    prev = blocked.get(key)",
	"    pexp = prev.get('expires_at') if isinstance(prev, dict) else None",
	"    finite = isinstance(pexp, (int, float)) and not isinstance(pexp, bool) and math.isfinite(pexp)",
	"    ended = isinstance(prev, dict) and prev.get('cooldown') is True and finite and pexp <= now",
	"    active = isinstance(prev, dict) and not ended",
	"    if active and (not prev.get('cooldown') or not finite): sys.exit(0)",
	"    if quota_exp:",
	"        exp = now + int(quota_exp)",
	"        if active and finite and pexp >= exp: sys.exit(0)",
	"        blocked[key] = {'cooldown': True, 'strikes': 1, 'blocked_at': now, 'probe_after': min(exp, now + 1800), 'expires_at': exp, 'reason': reason}",
	"    else:",
	"        pa = prev.get('probe_after') if active else None",
	"        pa_fin = isinstance(pa, (int, float)) and not isinstance(pa, bool) and math.isfinite(pa)",
	"        if pa_fin and pa > now: sys.exit(0)",
	"        st = prev.get('strikes') if active else None",
	"        strikes = ((st if isinstance(st, int) and not isinstance(st, bool) and st >= 1 else 1) + 1) if pa_fin else 1",
	"        delay = min(900, 180 * (2 ** min(strikes - 1, 6)))",
	"        exp = max(now + max(delay * 2, 900), int(pexp) if active and finite else 0)",
	"        blocked[key] = {'cooldown': True, 'strikes': strikes, 'blocked_at': now, 'probe_after': now + delay, 'expires_at': exp, 'reason': reason}",
	"    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path) or '.', prefix='.providers-blocked.json.')",
	"    try:",
	"        with os.fdopen(fd, 'w') as out:",
	"            json.dump({**data, 'blocked': blocked}, out); out.flush(); os.fsync(out.fileno())",
	"        os.replace(tmp, path)",
	"    except BaseException:",
	"        os.unlink(tmp); raise",
].join("\\n");

function recordSharedCooldown(key: string, errorMessage: string): void {
	const id = SHARED_IDENTITIES[key];
	if (!id) return;
	try {
		const isQuota = HARD_QUOTA.test(errorMessage) || QUOTA_LIKE.test(errorMessage);
		const quotaSec = isQuota ? String(Math.max(3600, Math.round(blockDuration(errorMessage) / 1000))) : "";
		execFileSync("/usr/bin/python3", ["-c", SHARED_LOCK_SCRIPT, SHARED_BLOCKS_PATH, id, errorMessage.slice(0, 200), quotaSec], { stdio: "ignore", timeout: 5000 });
	} catch (error) {
		console.error(`task-router: could not update ${SHARED_BLOCKS_PATH}: ${error}`);
	}
}
"""
SHARED_CHECK = (
    '\tif (sharedBlocked().has(SHARED_IDENTITIES[entry.key] ?? "")) return "blocked in the shared provider store";\n'
)
BLOCK_ANCHOR = "\tconst block = blocks[entry.key];\n"
EXEC_IMPORT_ANCHOR = 'import { join } from "node:path";\n'
EXEC_IMPORT = 'import { execFileSync } from "node:child_process";\n'
BLOCK_MODEL_ANCHOR = "function blockModel(key: string, errorMessage: string): void {\n"
RECORD_SHARED_CALL = "\trecordSharedCooldown(key, errorMessage);\n"
ROUTER_PATCHES = (
    (
        "\t\tconst limitHit = LIMIT.test(errorMessage) && !OVERLOADED.test(errorMessage);\n",
        "\t\tconst limitHit = LIMIT.test(errorMessage) || OVERLOADED.test(errorMessage);\n",
        "limitHit check",
    ),
    (
        "\tconst entry = picked?.entry ?? soonestRateLimited(name, ctx);\n",
        "\tconst entry = picked?.entry;\n",
        "fail-fast entry selection",
    ),
)
OWNERSHIP_PARAGRAPH = re.compile(r" \* Ownership:.*?\n \*\n", re.DOTALL)
OWNERSHIP_TEXT = (
    " * Ownership: mac-ops install_coordinator.py regenerates the ROUTES table on every\n"
    " * install from coordinator/models.json in the mac-ops checkout. Change the model\n"
    " * list there and reinstall; this file is overwritten.\n"
    " *\n"
)
POLICY_PARAGRAPH = re.compile(r" \* Routing policy.*?\n(?= \* Reviews are not routed)", re.DOTALL)
POLICY_TEXT = (
    " * Routing policy: every route tries the pi models of the build list in\n"
    " * coordinator/models.json, in that order, and skips any the shared provider\n"
    " * store (providers-blocked.json in the queue folder) has blocked.\n"
)
ARCHIVE_DIR = ".coordinator/archive/2026-11-18-model-lists"
ARCHIVED_LISTS_FILE = "tickets.json.models-and-types.json"
OLD_LIST_SECTIONS = ("models", "types")
OLD_LIST_FILES = (
    (".coordinator", "tickets.json.bak-*"),
    (".pi/agent/extensions", "task-router-blocks.json*"),
)
ARCHIVE_README = (
    "# Model lists replaced by models.json (2026-11-18)\n\n"
    "`~/.coordinator/models.json` is the only place models are listed. "
    "These files held the lists it replaced:\n\n"
    f"- `{ARCHIVED_LISTS_FILE}`: the `models` and `types` sections of `tickets.json`.\n"
    "- `tickets.json.bak-*`: earlier backups of `tickets.json`.\n"
    "- `task-router-blocks.json*`: the pi route block list from the extensions folder.\n\n"
    "To roll back, reinstall the earlier mac-ops release, put the `models` and `types` "
    "sections back into `~/.coordinator/tickets.json`, and move the other files back "
    "to where they were.\n"
)
# The pi coordinator's own files: guard extension, sandbox profile, settings,
# phone relay note and launchers.
PI_BIN_FILES = ("coord-pi", "coord-ask", "coord-phone", "kpane", "kshow")
TOOLS_DIR = "coordinator/tools"
PI_FILES = (
    ("extensions/coordinator.ts", ".pi/agent-coordinator/extensions/coordinator.ts"),
    ("coordinator.sb", ".pi/agent-coordinator/coordinator.sb"),
    ("settings.json", ".pi/agent-coordinator/settings.json"),
    ("antigravity-acp-provider/config.json", ".pi/agent-coordinator/antigravity-acp-provider/config.json"),
    ("subagent-manager/settings.json", ".pi/agent-coordinator/subagent-manager/settings.json"),
    ("subagent-manager/agents/architect.yml", ".pi/agent-coordinator/subagent-manager/agents/architect.yml"),
    ("subagent-manager/agents/coder.yml", ".pi/agent-coordinator/subagent-manager/agents/coder.yml"),
    ("subagent-manager/agents/researcher.md", ".pi/agent-coordinator/subagent-manager/agents/researcher.md"),
    ("subagent-manager/agents/reviewer.yml", ".pi/agent-coordinator/subagent-manager/agents/reviewer.yml"),
    ("subagent-manager/agents/tasker.yml", ".pi/agent-coordinator/subagent-manager/agents/tasker.yml"),
    ("subagent-manager/agents/writer.yml", ".pi/agent-coordinator/subagent-manager/agents/writer.yml"),
    ("phone-relay/CLAUDE.md", ".pi/agent-coordinator/phone-relay/CLAUDE.md"),
)
RETIRED_PI_FILES = (".pi/agent-coordinator/subagent-manager/agents/researcher.yml",)
TURN_CAP_JOB = "dev.coordinator.turncap"
# The jobs the coordinator retired. A retired job has no plist in the
# repository, so the installer must also take the installed copy away and
# unload the running job: otherwise the job stays loaded and keeps
# running. dev.coordinator.overnight ran the same `overnight shift` as
# dev.coordinator.lanes; the lanes job is kept because the lane watchdog and
# the tick check its label and lanes.log.
RETIRED_JOBS: tuple[str, ...] = ("dev.coordinator.overnight",)
RETIRED_FILES = (("loop", "turn_cap.py"), ("loop", "board.py"))
# The overnight runner's on-disk contract. The folders come from the
# overnight runner spec (section 6, revision 2). The shift keeps no second
# queue here: the board is the list.
OVERNIGHT_DIRS = ("run", "receipts", "inbox", "staging")
OVERNIGHT_README = ("overnight", "README.md")
SELFTEST_PROOF_PATH = "tests/overnight_selftest_proof.py"
SELFTEST_HELPER_PROOFS = (
    ("board_integrity.py", "tests/board_integrity_proof.py"),
    ("live_smoke.py", "tests/live_smoke_proof.py"),
    ("script_results.py", "tests/script_results_proof.py"),
)
HILLCLIMB_SOURCE = "coordinator/evals/hillclimb"
LOOP_SOURCE = "coordinator/loop"
LOOP_FILES = ("stuck.py", "watch.py")
HILLCLIMB_FILES = ("build_labels.py", "daily3.py", "burst.py", "arms/plain_agent.py", "README.md")
DRIFT_CODE_SUFFIXES = (".py", ".sh", ".mjs", ".ts")
DRIFT_SKIP_DIRS = frozenset(
    ("archive", "backups", "evidence", "five-pass", "inbox", "notes", "thoughts", "migration", "__pycache__")
)
LOCAL_ONLY_CODE = ("set-posthog*.sh", "set-alpha-*.sh")
GITIGNORE_ENTRY = ".overnight/"
GITIGNORE_BLOCK = (
    "# Overnight runner scratch, installed by mac-ops\n"
    "# The overnight shift's folders hold receipts and logs, never code.\n"
    ".overnight/\n"
)
# A python interpreter running the monitor script and nothing else. A page of
# the script, a grep of it, or a build job that mentions it does not match.
MONITOR_PATTERN = r"[Pp]ython[0-9.]* .*/\.local/bin/turn_cap\.py( --[A-Za-z0-9-]+)*$"
V2_TICK_JOB = "dev.coordinator.v2.tick"
ACP_SUPERVISOR_JOB = "dev.coordinator.acp-supervisor"
M1_HEALTH_JOB = "dev.coordinator.m1-health"
V2_JOBS = (V2_TICK_JOB, ACP_SUPERVISOR_JOB, M1_HEALTH_JOB)
V2_TICK_INTERVAL = 60
V2_LIB_DIR = ".local/lib/coordinator-v2"
V2_FLAG, V2_FLAG_ON = "MAC_OPS_HARNESS_V2", frozenset({"1", "true", "yes", "on"})
V2_TIERS = ("journal", "claims", "route", "launch", "gate", "fix", "land", "reap", "start", "ask")
V2_RETIRED_JOBS: tuple[str, ...] = (
    "dev.coordinator.daily3", "dev.coordinator.dispatch", "dev.coordinator.drive",
    "dev.coordinator.gatekeep", "dev.coordinator.inbox", "dev.coordinator.lanes",
    "dev.coordinator.overnight", "dev.coordinator.spend", "dev.coordinator.tick",
    "dev.coordinator.turncap",
)


def tools_plan(checkout: Path, home: Path) -> list[tuple[Path, Path, int]]:
    """Return the kept CLI tools, worktree scanner, and pi helpers installed into ~/.local/bin."""
    root = checkout / "coordinator"
    tools_root = checkout / TOOLS_DIR
    items: list[tuple[Path, Path, int]] = []
    if tools_root.is_dir():
        items += [
            (source, home / ".local/bin" / source.relative_to(tools_root),
             0o755 if os.access(source, os.X_OK) else 0o644)
            for source in sorted(tools_root.rglob("*"))
            if source.is_file() and "__pycache__" not in source.parts
            and source.suffix != ".pyc"
        ]
    scan = checkout / WORKTREE_SCAN_DIR / "scan.sh"
    if scan.is_file():
        items.append((scan, home / ".local/bin/worktree-scan", 0o755))
    pi_bin = root / "pi/bin"
    for name in PI_BIN_FILES:
        src = pi_bin / name
        if src.is_file():
            items.append((src, home / ".local/bin" / name, 0o755))
    return items


def retired_bin_links(home: Path, wanted_bin: set[Path]) -> list[Path]:
    """Return ~/.local/bin symlinks into the coordinator release that are no longer wanted."""
    bin_root = home / ".local/bin"
    if not bin_root.is_dir():
        return []
    prefix = "../lib/coordinator/current/"
    retired: list[Path] = []
    for entry in sorted(bin_root.iterdir()):
        if not entry.is_symlink() or entry in wanted_bin:
            continue
        try:
            raw = os.readlink(entry)
        except OSError:
            continue
        if raw.startswith(prefix):
            retired.append(entry)
    return retired


def plan(checkout: Path, home: Path) -> list[tuple[Path, Path, int]]:
    root = checkout / "coordinator"
    items = tools_plan(checkout, home)
    items += [
        (root / "config" / name, home / ".coordinator" / name, 0o644)
        for name in CONFIG_FILES
        if name not in LOCAL_CONFIG_FILES
        or not (home / ".coordinator" / name).exists()
    ]
    items.append((root / "models.json", home / ".coordinator/models.json", 0o644))
    pi_root = root / "pi"
    items += [
        (pi_root / relative, home / live, 0o644) for relative, live in PI_FILES
    ]
    return items


def shim_item(checkout: Path, home: Path, path: str) -> tuple[Path, bytes, int] | None:
    """Return the observation shim for ~/.local/bin/gh, or None when it would
    not run first. The real gh is resolved once, here, from PATH without the
    shim's own folder, and baked into the installed file."""
    target = home / ".local/bin/gh"
    folders = path.split(os.pathsep)
    real = shutil.which("gh", path=os.pathsep.join(f for f in folders if f != str(target.parent)))
    if real is None:
        return None
    if Path(real).resolve() == target.resolve():
        raise RuntimeError(f"{real} is the shim itself; refusing to install it")
    if str(target.parent) not in folders or folders.index(str(target.parent)) > folders.index(str(Path(real).parent)):
        return None
    source = (checkout / "coordinator/shim/gh").read_text().replace("@REAL_GH@", real)
    return target, source.encode(), 0o755


def task_router_text(text: str, routes: dict[str, list[str]], identities: dict[str, str]) -> str:
    """Return the task-router.ts text with its ROUTES table rebuilt from routes.

    Each route tries the models routes lists for it in order, at the route's thinking
    level. identities names each route's entry in the shared provider store, and
    the router skips an entry that store has blocked each time it picks one. The
    header paragraphs that told a reader to edit the table by hand are replaced."""
    lines = "".join(
        f"\t{route}: [{', '.join(json.dumps(f'{model}:{level}') for model in routes[route])}],\n"
        for route, level in ROUTE_LEVELS.items()
    )
    shared = "".join(f"\t{json.dumps(spec)}: {json.dumps(identity)},\n" for spec, identity in identities.items())
    block = (f"{ROUTES_COMMENT}const ROUTES: Record<string, string[]> = {{\n{lines}}};\n"
             f"const SHARED_IDENTITIES: Record<string, string> = {{\n{shared}}};\n{SHARED_BLOCKS}{ROUTES_END}")
    for pattern, replacement in (
        (ROUTES_BLOCK, block),
        (OWNERSHIP_PARAGRAPH, OWNERSHIP_TEXT),
        (POLICY_PARAGRAPH, POLICY_TEXT),
    ):
        text, count = pattern.subn(lambda _match, new=replacement: new, text, count=1)
        if not count:
            raise RuntimeError(f"task-router.ts has no section matching {pattern.pattern[:40]}")
    if EXEC_IMPORT not in text:
        if text.count(EXEC_IMPORT_ANCHOR) != 1:
            raise RuntimeError("task-router.ts has no single node:path import")
        text = text.replace(EXEC_IMPORT_ANCHOR, EXEC_IMPORT_ANCHOR + EXEC_IMPORT)
    if SHARED_CHECK not in text:
        if text.count(BLOCK_ANCHOR) != 1:
            raise RuntimeError("task-router.ts has no single place to check the shared provider store")
        text = text.replace(BLOCK_ANCHOR, SHARED_CHECK + BLOCK_ANCHOR)
    if RECORD_SHARED_CALL not in text:
        if text.count(BLOCK_MODEL_ANCHOR) != 1:
            raise RuntimeError("task-router.ts has no single blockModel function")
        text = text.replace(BLOCK_MODEL_ANCHOR, BLOCK_MODEL_ANCHOR + RECORD_SHARED_CALL)
    for old, new, label in ROUTER_PATCHES:
        if new in text:
            continue
        if text.count(old) != 1:
            raise RuntimeError(f"task-router.ts has no single {label}")
        text = text.replace(old, new)
    return text


def parse_tickets(data: bytes) -> dict:
    config = json.loads(data)
    if not isinstance(config, dict):
        raise ValueError("tickets.json must contain a JSON object")
    return config


def add_missing_keys(live: dict, defaults: dict) -> dict:
    merged = dict(live)
    for key, value in defaults.items():
        if key not in live:
            merged[key] = value
        elif isinstance(live[key], dict) and isinstance(value, dict):
            merged[key] = add_missing_keys(live[key], value)
    return merged


def render_live_tickets(data: bytes, defaults: bytes) -> bytes | None:
    live = parse_tickets(data)
    merged = add_missing_keys(live, parse_tickets(defaults))
    for section in OLD_LIST_SECTIONS:
        merged.pop(section, None)
    if merged == live:
        return None
    return (json.dumps(merged, indent=2) + "\n").encode()


def old_list_files(home: Path) -> list[Path]:
    return sorted(
        path for folder, pattern in OLD_LIST_FILES for path in (home / folder).glob(pattern)
    )


def archive_model_lists(home: Path) -> list[Path]:
    """Copy the old lists into the archive and move the old list files there.

    Nothing is deleted. The copy of the `models` and `types` sections is taken
    from the live tickets.json before the install strips them, so it runs
    before the files are written."""
    archive = home / ARCHIVE_DIR
    live = read_regular(home / ".coordinator/tickets.json")
    config = parse_tickets(live[0]) if live is not None else {}
    sections = {k: config[k] for k in OLD_LIST_SECTIONS if k in config}
    moved = []
    if sections:
        copy = (json.dumps(sections, indent=2) + "\n").encode()
        target = archive / ARCHIVED_LISTS_FILE
        existing = read_regular(target)
        if existing is not None and existing[0] != copy:
            target = archive / f"tickets.json.models-and-types.{digest(copy)[:16]}.json"
            existing = read_regular(target)
        if existing is None:
            atomic_write(target, copy, 0o644)
            moved.append(target)
    for path in old_list_files(home):
        archive.mkdir(parents=True, exist_ok=True)
        target = archive / path.name
        if target.exists():
            stem = f"{path.name}.{digest(path.read_bytes())[:16]}"
            target = archive / stem
            count = 1
            while target.exists():
                count += 1
                target = archive / f"{stem}.{count}"
        path.rename(target)
        moved.append(target)
    if moved:
        atomic_write(archive / "README.md", ARCHIVE_README.encode(), 0o644)
    return moved


def checkout_pi_models(checkout: Path) -> tuple[dict[str, list[str]], dict[str, str]]:
    source = checkout / "coordinator/tools/models.py"
    spec = importlib.util.spec_from_file_location("checkout_models", source)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Cannot load coordinator models from {source}")
    models = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(models)
    with mock.patch.dict(os.environ, {"COORDINATOR_MODELS": str(checkout / "coordinator/models.json")}):
        return {route: models.pi_routes(route) for route in ROUTE_LEVELS}, models.pi_identities()


def coordinator_dir(home: Path, override: str | None = None) -> Path:
    """Return the coordinator runtime folder that holds the overnight layout.

    The default is the runtime folder the coordinator already uses. An
    override lets a caller point the installer at another checkout."""
    if override:
        return Path(override).expanduser()
    from_env = os.environ.get("MAC_OPS_COORDINATOR_DIR")
    if from_env:
        return Path(from_env).expanduser()
    return home / "Code" / "coordinator"


def overnight_root(coordinator: Path) -> Path:
    return coordinator / ".overnight"


def overnight_dirs(coordinator: Path) -> list[Path]:
    root = overnight_root(coordinator)
    return [root / name for name in OVERNIGHT_DIRS]


def git_toplevel(path: Path) -> Path | None:
    """Return the repository that contains path, or None when there is none."""
    output = run_quiet(["git", "-C", str(path), "rev-parse", "--show-toplevel"])
    if output is None:
        return None
    top = output.strip()
    return Path(top) if top else None


def git_ignored(coordinator: Path) -> bool:
    """Return True when git already ignores the overnight folder."""
    result = run_status(["git", "-C", str(coordinator), "check-ignore", "-q",
                         str(overnight_root(coordinator))])
    return result == 0


def gitignore_item(coordinator: Path) -> tuple[Path, bytes] | None:
    """Return the ignore file to write and its new bytes, or None when the
    overnight folder is already ignored or no repository contains it."""
    top = git_toplevel(coordinator)
    if top is None:
        return None
    if git_ignored(coordinator):
        return None
    ignore = top / ".gitignore"
    try:
        current = read_regular(ignore)
    except OSError as exc:
        # A symlinked ignore file, or one that cannot be read, is left alone.
        print(f"Warning: leaving {ignore} alone: {exc}")
        return None
    text = current[0].decode("utf-8", "replace") if current else ""
    if any(line.strip() == GITIGNORE_ENTRY for line in text.splitlines()):
        return None
    body = text.rstrip("\n")
    updated = (body + "\n\n" + GITIGNORE_BLOCK) if body else GITIGNORE_BLOCK
    return ignore, updated.encode()


def render_plists(checkout: Path, home: Path) -> list[tuple[bytes, Path]]:
    folder = checkout / "coordinator/launchd"
    # The home path lands in XML text, so it is escaped before substitution.
    replacement = escape(str(home)).encode()
    return [
        (
            src.read_bytes().replace(HOME_TOKEN.encode(), replacement),
            home / "Library/LaunchAgents" / src.name,
        )
        for src in sorted([*folder.glob("*.plist"), checkout / WORKTREE_SCAN_DIR / "com.shyam.worktree-scan.plist"])
    ]


def log_dirs(rendered: list[tuple[bytes, Path]]) -> set[Path]:
    """Return the directories the rendered jobs write their logs into."""
    dirs = set()
    for data, target in rendered:
        try:
            parsed = plistlib.loads(data)
        except (plistlib.InvalidFileException, ExpatError, ValueError) as exc:
            raise RuntimeError(f"Unreadable launchd job {target.name}: {exc}") from exc
        for key in ("StandardOutPath", "StandardErrorPath"):
            value = parsed.get(key)
            if isinstance(value, str) and value:
                dirs.add(Path(value).parent)
    return dirs


def ensure_log_dirs(dirs: set[Path], home: Path) -> tuple[list[Path], list[Path]]:
    """Create the log directories this installer owns. launchd does not create
    them, and a job whose log path is missing does not start. Only directories
    under ~/Library/Logs belong to the installer; a job that logs into another
    checkout keeps that directory to itself. Every level below the home
    directory is created on its own and a symlinked level is refused, so the
    tree is never written through a planted link. A refused directory is
    reported and left alone; it must not fail the rest of the install."""
    root = home / "Library/Logs"
    created = []
    refused = []
    for directory in sorted(dirs):
        if not directory.is_relative_to(root) or directory.is_dir():
            continue
        try:
            create_dir_chain(directory, home)
        except ValueError as exc:
            refused.append(directory)
            print(f"Warning: {exc}")
            continue
        created.append(directory)
    return created, refused


def create_dir_chain(directory: Path, home: Path) -> None:
    """Create directory and its missing parents, one level at a time."""
    current = home
    for part in directory.relative_to(home).parts:
        current = current / part
        if current.is_symlink():
            raise ValueError(f"Refusing to create a directory through a symlink: {current}")
        if current.exists():
            continue
        current.mkdir()


def monitor_pids(output: str) -> list[int]:
    pids = []
    for line in output.splitlines():
        head = line.split(" ", 1)[0].strip()
        if head.isdigit():
            pids.append(int(head))
    return pids


def require_real_home() -> None:
    actual = Path(pwd.getpwuid(os.getuid()).pw_dir).resolve()
    configured = os.environ.get("HOME")
    home = Path(configured).resolve() if configured else None
    temporary = home is not None and any(
        home.is_relative_to(root) for root in (Path("/tmp").resolve(), Path("/private/tmp"))
    )
    if home != actual or temporary:
        raise RuntimeError("Refusing coordinator install or launchctl: HOME must be the real user home and outside /tmp")


def run_quiet(argv: list[str]) -> str | None:
    """Run a command and return its output, or None when it cannot run."""
    if argv and Path(argv[0]).name == "launchctl":
        require_real_home()
    try:
        result = subprocess.run(
            argv, capture_output=True, text=True, timeout=15, check=False
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return result.stdout


def run_status(argv: list[str], *, capture_error: list[str] | None = None) -> int | None:
    """Run a command and return its exit code, or None when it cannot run.

    When capture_error is given, the text the command refused with is
    appended to it, so a refusal can be reported as it was written."""
    if argv and Path(argv[0]).name == "launchctl":
        require_real_home()
    try:
        result = subprocess.run(
            argv, capture_output=True, text=True, timeout=15, check=False
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if capture_error is not None:
        capture_error.append((result.stderr or result.stdout or "").strip())
    return result.returncode


def run_status_text(argv: list[str]) -> tuple[int | None, str]:
    """Run a command and return its exit code and the text it refused with."""
    errors: list[str] = []
    code = run_status(argv, capture_error=errors)
    return code, (errors[0] if errors else "")


def parse_launchd_pid(output: str) -> int | None:
    """Read the pid from launchctl output, in the list form or the print
    form."""
    for line in output.splitlines():
        stripped = line.strip()
        if stripped.startswith('"PID"'):
            value = stripped.split("=", 1)[1].strip().rstrip(";").strip('"')
            if value.isdigit():
                return int(value)
        if stripped.startswith("pid ="):
            value = stripped.split("=", 1)[1].strip()
            if value.isdigit():
                return int(value)
    return None


def retired_plist(label: str, home: Path) -> Path:
    """Return the installed path of a retired job's plist."""
    return home / "Library" / "LaunchAgents" / f"{label}.plist"


def retired_plists(home: Path) -> list[Path]:
    """Return the installed plists of the retired jobs that are still there.

    One helper builds the list, so the dry run, the status and the
    retirement itself all name the same paths the same way."""
    paths = [retired_plist(label, home) for label in RETIRED_JOBS]
    return [path for path in paths if path.is_file()]


def retired_files(coordinator: Path) -> list[Path]:
    paths = [coordinator.joinpath(*parts) for parts in RETIRED_FILES]
    return [path for path in paths if path.is_file()]


def retired_pi_files(home: Path) -> list[Path]:
    paths = [home / relative for relative in RETIRED_PI_FILES]
    return [path for path in paths if not path.is_symlink() and path.is_file()]


def retire_pi_files(home: Path) -> list[str]:
    notes: list[str] = []
    for path in retired_pi_files(home):
        try:
            path.unlink()
        except OSError as exc:
            notes.append(f"Could not remove retired pi file {path}: {exc}")
            continue
        notes.append(f"Removed retired pi file {path}.")
    return notes


def _job_loaded_state(label: str) -> bool | None:
    """Return True when loaded, False when confirmed absent (exit 113), or None when indeterminate."""
    code = run_status(["launchctl", "list", label])
    if code == 0:
        return True
    if code == 113:
        return False
    return None


def job_loaded(label: str) -> bool:
    """Return True when launchd has the job loaded."""
    return _job_loaded_state(label) is True


def retire_jobs(home: Path) -> list[str]:
    """Unload the retired jobs and remove the installed copy of their plists.

    The running job is only unloaded for the real home: a temporary home (a
    proof or a test) never touches the jobs of the machine, it only removes
    the copy it holds. The real install finds the installed plist and
    unloads the job with it.

    Every step is best effort and every refusal is reported: a job that
    cannot be unloaded must be said out loud, not hidden."""
    notes: list[str] = []
    live = home == Path.home()
    for label in RETIRED_JOBS:
        plist = retired_plist(label, home)
        if not plist.is_file():
            continue
        if not live:
            notes.append(
                f"Removed {plist}. The running job was left alone: this is "
                "not the real home."
            )
        else:
            uid = os.getuid()
            code = run_status(["launchctl", "bootout", f"gui/{uid}/{label}"])
            if code == 0:
                notes.append(f"Unloaded the retired job {label}.")
            elif job_loaded(label):
                notes.append(
                    f"The retired job {label} is still loaded: launchctl "
                    f"bootout gui/{uid}/{label} did not work. Stop it by hand."
                )
            else:
                notes.append(f"The retired job {label} was not loaded.")
        try:
            plist.unlink()
        except OSError as exc:
            notes.append(f"Could not remove {plist}: {exc}")
            continue
        notes.append(f"Removed the retired job's plist {plist}.")
    return notes


def is_real_home(home: Path) -> bool:
    """Return True when home is the home of this user.

    A temporary home (a proof or a test) must never touch the jobs of the
    machine. The same rule retire_jobs follows decides here."""
    return home == Path.home()


def plist_label(data: bytes) -> str | None:
    """Return the launchd label of a rendered plist, or None when it has none."""
    try:
        parsed = plistlib.loads(data)
    except (plistlib.InvalidFileException, ExpatError, ValueError):
        return None
    label = parsed.get("Label")
    return label if isinstance(label, str) and label else None


def changed_launchd_jobs(
    pending: list[tuple[Path, bytes, int]]
) -> list[tuple[str | None, Path]]:
    """Return the launchd jobs whose plist this run changed.

    Only a plist that changed is a job to reload: a job whose installed file
    is already the wanted one keeps running what it runs."""
    jobs = []
    for target, data, _mode in pending:
        if target.parent.name != "LaunchAgents":
            continue
        jobs.append((plist_label(data), target))
    return jobs


def job_released(label: str, uid: int, timeout: float = 15.0) -> bool:
    """Wait until launchd lets go of the label, and say whether it did.

    launchd keeps the old service for a moment after the bootout. A
    bootstrap that arrives while the old service is still winding down is
    refused with "Operation already in progress", so waiting for the
    release belongs to the reload: the bootout and the bootstrap still run
    once each, and nothing is retried with other flags."""
    deadline = time.monotonic() + timeout
    while True:
        code = run_status(["launchctl", "print", f"gui/{uid}/{label}"])
        if code is None:
            return False
        if code != 0:
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.2)


def reload_job(label: str, plist: Path, uid: int, timeout: float = 15.0) -> str:
    """Reload one launchd job and report what launchctl said.

    The job is booted out first, then bootstrapped from the written plist.
    A job that is not loaded says so, and that is not a refusal: the
    bootstrap alone is enough. A real refusal is reported with the text
    launchctl wrote, and is not retried with other flags."""
    code, error = run_status_text(["launchctl", "bootout", f"gui/{uid}/{label}"])
    if code is None:
        return f"Refused to reload the launchd job {label}: launchctl could not be run."
    if code != 0 and job_loaded(label):
        return (
            f"Refused to reload the launchd job {label}: launchctl bootout "
            f"gui/{uid}/{label} failed: {error}"
        )
    if not job_released(label, uid, timeout):
        return (
            f"Refused to reload the launchd job {label}: launchd kept the job "
            f"after the bootout, so the new plist was not loaded."
        )
    code, error = run_status_text(["launchctl", "bootstrap", f"gui/{uid}", str(plist)])
    if code == 0:
        return f"Reloaded the launchd job {label}."
    if job_loaded(label):
        return (
            f"Reloaded the launchd job {label}: launchd had loaded the new "
            f"plist itself."
        )
    return (
        f"Refused to reload the launchd job {label}: launchctl bootstrap "
        f"gui/{uid} {plist} failed: {error} The job is not loaded now."
    )


def reload_jobs(home: Path, jobs: list[tuple[str | None, Path]]) -> list[str]:
    """Reload the launchd jobs whose plist changed in this run.

    Only the real home touches the jobs of the machine: a temporary home
    writes its own files and leaves every running job alone, the same rule
    retire_jobs follows."""
    notes: list[str] = []
    if not is_real_home(home):
        for label, plist in jobs:
            name = label or plist.name
            notes.append(f"Skipped the reload of {name}: this is not the real home.")
        return notes
    uid = os.getuid()
    for label, plist in jobs:
        if label is None:
            notes.append(f"Refused to reload {plist}: the plist names no launchd job.")
            continue
        notes.append(reload_job(label, plist, uid))
    return notes


def launchd_pid(label: str) -> int | None:
    """Find the pid of a loaded job. launchctl list works in every domain, so a
    job loaded by the legacy launchctl load is still recognised."""
    listed = run_quiet(["launchctl", "list", label])
    if listed is not None:
        pid = parse_launchd_pid(listed)
        if pid is not None:
            return pid
    printed = run_quiet(["launchctl", "print", f"gui/{os.getuid()}/{label}"])
    return parse_launchd_pid(printed) if printed is not None else None


def manual_pids(pids: list[int], owned: int | None) -> list[int]:
    """Drop the process launchd owns."""
    return [pid for pid in pids if pid != owned]


def manual_monitors(label: str = TURN_CAP_JOB) -> list[int]:
    """Return the turn-cap monitors that launchd does not own. The monitor has
    no lock, so a hand-started copy and the job would double-interrupt
    threads."""
    output = run_quiet(["pgrep", "-fl", MONITOR_PATTERN])
    if output is None:
        return []
    owned = launchd_pid(label)
    return manual_pids(monitor_pids(output), owned)


@contextlib.contextmanager
def safe_parent(target: Path, *, create: bool = False, allow_link: str | None = None):
    """Pin every directory without following symlinks, including during replacement."""
    target = target.absolute()
    if ".." in target.parts:
        raise ValueError(f"Unsafe path: {target}")
    fd = os.open(target.anchor, os.O_RDONLY | os.O_DIRECTORY)
    try:
        for part in target.parts[1:-1]:
            if create:
                try:
                    os.mkdir(part, 0o755, dir_fd=fd)
                except FileExistsError:
                    pass
            child = os.open(
                part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd
            )
            os.close(fd)
            fd = child
        try:
            info = os.stat(target.name, dir_fd=fd, follow_symlinks=False)
        except FileNotFoundError:
            pass
        else:
            ok_link = stat.S_ISLNK(info.st_mode) and allow_link is not None and (allow_link == "*" or os.readlink(target.name, dir_fd=fd) == allow_link)
            if not ok_link and not stat.S_ISREG(info.st_mode):
                raise ValueError(f"Not a regular file: {target}")
        yield fd
    finally:
        os.close(fd)


def bin_link_target(target: Path, home: Path) -> str | None:
    bin_root = home / ".local/bin"
    return os.path.relpath(home / BIN_RELEASES / "current" / target.relative_to(bin_root), target.parent) if target.is_relative_to(bin_root) else None
def current_release_dir(home: Path) -> Path | None:
    link = home / BIN_RELEASES / "current"
    with contextlib.suppress(FileNotFoundError):
        with safe_parent(link, allow_link="*") as p: raw = os.readlink(link.name, dir_fd=p)
        parts = Path(raw).parts
        if len(parts) != 2 or parts[0] != "releases" or parts[1] in ("", ".", "..") or raw.startswith("/"):
            raise ValueError(f"Unexpected release link: {link} -> {raw}")
        return link.parent / parts[0] / parts[1]
    return None
def read_regular(target: Path, home: Path | None = None):
    allow = bin_link_target(target, home) if home is not None else None
    try:
        with safe_parent(target, allow_link=allow) as parent:
            if allow and stat.S_ISLNK(os.stat(target.name, dir_fd=parent, follow_symlinks=False).st_mode):
                rel = current_release_dir(home)
                return None if rel is None else read_regular(rel / target.relative_to(home / ".local/bin"))
            fd = os.open(
                target.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent
            )
            with os.fdopen(fd, "rb") as stream:
                info = os.fstat(stream.fileno())
                if not stat.S_ISREG(info.st_mode):
                    raise ValueError(f"Not a regular file: {target}")
                return stream.read(), info
    except FileNotFoundError:
        return None


def atomic_write(target: Path, data: bytes, mode: int, *, allow_link: str | None = None) -> None:
    with safe_parent(target, create=True, allow_link=allow_link) as parent:
        name = f".mac-ops-coordinator-{uuid.uuid4().hex}"
        fd = os.open(
            name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
            0o600, dir_fd=parent,
        )
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(data)
                stream.flush()
                os.fchmod(stream.fileno(), mode)
                os.fsync(stream.fileno())
            os.replace(name, target.name, src_dir_fd=parent, dst_dir_fd=parent)
        finally:
            try:
                os.unlink(name, dir_fd=parent)
            except FileNotFoundError:
                pass


def atomic_symlink(target: Path, dest: str, *, allow_link: str | None = None) -> None:
    with safe_parent(target, create=True, allow_link=allow_link) as parent:
        name = f".mac-ops-link-{uuid.uuid4().hex}"
        os.symlink(dest, name, dir_fd=parent)
        try: os.replace(name, target.name, src_dir_fd=parent, dst_dir_fd=parent)
        finally:
            with contextlib.suppress(FileNotFoundError): os.unlink(name, dir_fd=parent)
def stage_bin_release(home: Path, items: list[tuple[Path, bytes, int]]) -> Path:
    bin_root, releases = home / ".local/bin", home / BIN_RELEASES / "releases"
    with safe_parent(releases / ".keep", create=True): pass
    stage, release = releases / f".stage-{uuid.uuid4().hex}", releases / f"{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:12]}"
    os.mkdir(stage, 0o755)
    try:
        for target, data, mode in items: atomic_write(stage / target.relative_to(bin_root), data, mode)
        os.rename(stage, release); return release
    except BaseException:
        shutil.rmtree(stage, ignore_errors=True); raise
def legacy_bin_readers(
    home: Path,
    migrated_at: float,
    managed_names: set[str] | frozenset[str] | tuple[str, ...] | None = None,
) -> list[int]:
    if home.resolve() != Path(pwd.getpwuid(os.getuid()).pw_dir).resolve():
        return []
    names: list[str] = []
    if managed_names is not None:
        names = sorted({n for n in managed_names if n})
        if not names:
            return []
    try:
        res = subprocess.run(["ps", "-eo", "pid=,lstart=,args="], capture_output=True, text=True, timeout=15, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        raise RuntimeError(f"Cannot check running ~/.local/bin readers via ps: {exc}") from exc
    if res.returncode != 0:
        raise RuntimeError(f"Cannot check running ~/.local/bin readers via ps: {(res.stderr or res.stdout).strip()}")
    prefix, raw_prefix = str((home / ".local/bin").resolve()) + "/", str(home / ".local/bin") + "/"
    pat = (
        re.compile(rf"(?:{re.escape(prefix)}|{re.escape(raw_prefix)})(?:{'|'.join(re.escape(n) for n in names)})(?=$|[\s\"'`;|&)])")
        if managed_names is not None
        else None
    )
    cutoff, pids, me = int(migrated_at) + 1, [], os.getpid()
    for line in res.stdout.splitlines():
        parts = line.split(None, 6)
        if len(parts) < 7 or not parts[0].isdigit():
            continue
        pid, args = int(parts[0]), parts[6]
        if pid == me or (not pat.search(args) if pat is not None else (prefix not in args and raw_prefix not in args)):
            continue
        try:
            started = time.mktime(time.strptime(" ".join(parts[1:6]), "%a %b %d %H:%M:%S %Y"))
        except ValueError:
            pids.append(pid)
            continue
        if started <= cutoff:
            pids.append(pid)
    return pids


def install_bin_atomic(home: Path, bin_wanted: list[tuple[Path, bytes, int]], backups: Path, state: list) -> bool:
    current, prev_dir = home / BIN_RELEASES / "current", current_release_dir(home)
    marker = home / BIN_RELEASES / ".migrated-at"
    prev_link = state[0] = f"releases/{prev_dir.name}" if prev_dir is not None else None
    missing_links, existing_links, pre_items = [], [], []
    for target, _, _ in bin_wanted:
        expected = bin_link_target(target, home)
        with safe_parent(target, create=True, allow_link=expected) as p:
            try:
                is_link = stat.S_ISLNK(os.stat(target.name, dir_fd=p, follow_symlinks=False).st_mode)
            except FileNotFoundError:
                missing_links.append((target, expected))
                continue
        cur = read_regular(target, home) if is_link else read_regular(target)
        if cur is not None:
            pre_items.append((target, cur[0], stat.S_IMODE(cur[1].st_mode)))
            if not is_link:
                existing_links.append((target, expected))
        elif not is_link:
            missing_links.append((target, expected))
    def expose(rel: Path) -> None:
        atomic_symlink(current, f"releases/{rel.name}", allow_link="*")
        state[2] = True
        if rel in state[1]:
            state[1].remove(rel)
    if existing_links:
        if prev_dir is not None and prev_dir.is_dir():
            seen_rel = {t.relative_to(home / ".local/bin") for t, _, _ in pre_items}
            for prev_file in sorted(prev_dir.rglob("*")):
                if not prev_file.is_file() or prev_file.is_symlink():
                    continue
                rel = prev_file.relative_to(prev_dir)
                if rel in seen_rel:
                    continue
                prev_cur = read_regular(prev_file)
                if prev_cur is not None:
                    pre_items.append((home / ".local/bin" / rel, prev_cur[0], stat.S_IMODE(prev_cur[1].st_mode)))
        pre = stage_bin_release(home, pre_items)
        state[1].append(pre)
        expose(pre)
        for target, expected in existing_links:
            backup_target(target, backups, home)
            atomic_symlink(target, expected, allow_link=expected)
        write(marker, f"{time.time():.6f}\n".encode(), 0o600, backups)
        return True
    saved_marker = read_regular(marker)
    if saved_marker is not None:
        try:
            migrated_at = float(saved_marker[0].decode().strip())
        except ValueError:
            migrated_at = time.time()
        managed = {str(t.relative_to(home / ".local/bin")) for t, _, _ in bin_wanted}
        if prev_dir is not None and prev_dir.is_dir():
            for prev_file in prev_dir.rglob("*"):
                if prev_file.is_file() and not prev_file.is_symlink():
                    managed.add(str(prev_file.relative_to(prev_dir)))
        if active := legacy_bin_readers(home, migrated_at, managed):
            raise RuntimeError(f"Waiting for legacy ~/.local/bin readers to exit before switching revision: {active}")
    release = stage_bin_release(home, bin_wanted)
    state[1].append(release)
    if prev_link is None:
        expose(release)
    for target, expected in missing_links:
        backup_target(target, backups, home)
        atomic_symlink(target, expected, allow_link=expected)
    if prev_link is not None:
        expose(release)
    return False
def backup_target(target: Path, backups: Path, home: Path | None = None) -> None:
    manifest_path = backups / "manifest.json"
    saved = read_regular(manifest_path)
    manifest = json.loads(saved[0]) if saved is not None else {"version": 1, "files": []}
    if not any(entry["path"] == str(target) for entry in manifest["files"]):
        original = read_regular(target, home)
        entry = {"path": str(target), "backup": None}
        if original is not None:
            contents, info = original
            name = f"file-{len(manifest['files']):04d}"
            atomic_write(backups / name, contents, stat.S_IMODE(info.st_mode))
            entry.update(
                backup=name, mode=stat.S_IMODE(info.st_mode),
                atime_ns=info.st_atime_ns, mtime_ns=info.st_mtime_ns,
            )
        manifest["files"].append(entry)
        atomic_write(manifest_path, json.dumps(manifest, indent=2).encode(), 0o600)
def write(target: Path, data: bytes, mode: int, backups: Path, home: Path | None = None) -> None:
    backup_target(target, backups, home)
    atomic_write(target, data, mode, allow_link=bin_link_target(target, home) if home is not None else None)


def changes(
    checkout: Path, home: Path, coordinator: Path | None = None, *, out_wanted: list | None = None
) -> list[tuple[Path, bytes, int]]:
    wanted = [
        (target, src.read_bytes(), mode) for src, target, mode in plan(checkout, home)
    ]
    wanted += [(target, data, 0o644) for data, target in render_plists(checkout, home)]
    shim = shim_item(checkout, home, os.environ.get("PATH", ""))
    if shim is not None:
        wanted.append(shim)
    router = home / TASK_ROUTER
    live_router = read_regular(router)
    if live_router is not None:
        text = task_router_text(live_router[0].decode(), *checkout_pi_models(checkout))
        wanted.append((router, text.encode(), stat.S_IMODE(live_router[1].st_mode)))
    tickets = home / ".coordinator/tickets.json"
    live_tickets = read_regular(tickets)
    if live_tickets is not None:
        defaults = (checkout / "coordinator/config/tickets.json").read_bytes()
        rendered = render_live_tickets(live_tickets[0], defaults)
        if rendered is not None:
            wanted.append((tickets, rendered, stat.S_IMODE(live_tickets[1].st_mode)))
    coordinator = coordinator or coordinator_dir(home)
    readme = checkout.joinpath("coordinator", *OVERNIGHT_README)
    if readme.is_file() and coordinator.is_dir():
        wanted.append(
            (overnight_root(coordinator) / "README.md", readme.read_bytes(), 0o644)
        )
    if coordinator.is_dir():
        source = checkout / HILLCLIMB_SOURCE
        for name in HILLCLIMB_FILES:
            wanted.append((coordinator / "evals/hillclimb" / name, (source / name).read_bytes(), 0o644))
        for name in LOOP_FILES:
            wanted.append((coordinator / "loop" / name, (checkout / LOOP_SOURCE / name).read_bytes(), 0o644))
    ignore = gitignore_item(coordinator)
    if ignore is not None:
        wanted.append((ignore[0], ignore[1], 0o644))
    if out_wanted is not None: out_wanted.extend(wanted)
    pending = []
    for target, data, mode in wanted:
        current = read_regular(target, home)
        if (
            current is None or current[0] != data
            or stat.S_IMODE(current[1].st_mode) != mode
        ):
            pending.append((target, data, mode))
    return pending


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def recorded_mod_hashes(home: Path) -> dict[str, str]:
    receipt = read_regular(home / ".local/state/mac-ops" / RECEIPT_NAME)
    return json.loads(receipt[0]).get("mod_hashes", {}) if receipt else {}


def split_local_mods(
    pending: list[tuple[Path, bytes, int]], home: Path, recorded: dict[str, str]
) -> tuple[list[tuple[Path, bytes, int]], list[Path]]:
    mods = home / MODS_DIR
    rest, kept = [], []
    for item in pending:
        target, data, _ = item
        current = read_regular(target) if target.is_relative_to(mods) else None
        owned = recorded.get(str(target), digest(data))
        if current is not None and current[0] != data and digest(current[0]) != owned:
            kept.append(target)
        else:
            rest.append(item)
    return rest, kept


def ensure_overnight_dirs(coordinator: Path, home: Path) -> list[Path]:
    """Create the overnight folders. A refused directory is reported and left
    alone; it must not fail the rest of the install."""
    if not coordinator.is_dir():
        return []
    base = home if coordinator.is_relative_to(home) else coordinator
    created = []
    for directory in overnight_dirs(coordinator):
        if directory.is_dir():
            continue
        try:
            create_dir_chain(directory, base)
        except ValueError as exc:
            print(f"Warning: {exc}")
            continue
        created.append(directory)
    return created


def smoke_checks(home: Path) -> list[dict]:
    results = []
    # `alarms.py` is the command the coordinator panel runs when Shyam
    # answers an alarm, so the install checks that it runs.
    for name, argument in (("ticket", "--help"), ("alarms.py", "--help")):
        command = ["/opt/homebrew/bin/python3", str(home / ".local/bin" / name), argument]
        try:
            result = subprocess.run(command, capture_output=True, text=True, timeout=30,
                                    env={**os.environ, "HOME": str(home)}, cwd=home)
            error = result.stderr.strip()
            healthy = result.returncode == 0
            if healthy and name == "coordq":
                try:
                    payload = json.loads(result.stdout)
                    healthy = isinstance(payload, dict) and "cap" in payload
                except ValueError:
                    healthy = False
                if not healthy:
                    error = "coordq status must return a JSON object with cap"
            results.append({"command": command, "healthy": healthy,
                            "returncode": result.returncode, "error": error})
        except (OSError, subprocess.TimeoutExpired) as exc:
            results.append({"command": command, "healthy": False, "error": str(exc)})
    return results


def require_healthy(home: Path) -> None:
    results = smoke_checks(home)
    if not all(result["healthy"] for result in results):
        raise RuntimeError("Coordinator smoke checks failed: " + json.dumps(results))


def restore_files(backups: Path, home: Path | None = None) -> None:
    saved = read_regular(backups / "manifest.json")
    if saved is None:
        return
    failures = []
    for entry in reversed(json.loads(saved[0])["files"]):
        target, allow = Path(entry["path"]), (bin_link_target(Path(entry["path"]), home) if home is not None else None)
        try:
            if entry["backup"] is None:
                with safe_parent(target, allow_link=allow) as parent:
                    try:
                        os.unlink(target.name, dir_fd=parent)
                    except FileNotFoundError:
                        pass
            else:
                original = read_regular(backups / entry["backup"])
                if original is None:
                    raise RuntimeError("Missing backup: " + entry["backup"])
                atomic_write(target, original[0], entry["mode"], allow_link=allow)
                with safe_parent(target) as parent:
                    os.utime(target.name, dir_fd=parent,
                             ns=(entry["atime_ns"], entry["mtime_ns"]),
                             follow_symlinks=False)
        except (OSError, ValueError, RuntimeError) as exc:
            failures.append(f"{target}: {exc}")
    if failures:
        raise RuntimeError("Rollback incomplete: " + "; ".join(failures))


def require_main_source(checkout: Path, *, dry_run: bool = False) -> str:
    refusal = "Cannot verify installer source against origin/main"

    def git(*args: str) -> str:
        try:
            return subprocess.check_output(
                ["git", "-C", str(checkout), *args],
                stderr=subprocess.PIPE, text=True, timeout=60,
            ).strip()
        except (subprocess.SubprocessError, OSError) as exc:
            raise RuntimeError(refusal) from exc

    top = Path(git("rev-parse", "--show-toplevel")).resolve()
    common = Path(git("rev-parse", "--path-format=absolute", "--git-common-dir")).resolve()
    if top != checkout.resolve() or common != top / ".git":
        raise RuntimeError("Installation requires the canonical checkout, not a linked worktree")
    if git("symbolic-ref", "--short", "HEAD") != "main":
        raise RuntimeError("Installation requires branch main")
    if git("status", "--porcelain", "--untracked-files=all"):
        raise RuntimeError("Installation requires a clean checkout")
    git("fetch", "origin", "+refs/heads/main:refs/remotes/origin/main")
    upstream = "refs/remotes/origin/main"
    head = git("rev-parse", "HEAD")
    target = git("rev-parse", upstream)
    if head == target:
        return head
    refusal = "Installation requires HEAD matching fetched origin/main"
    git("merge-base", "--is-ancestor", head, target)
    if git("symbolic-ref", "--short", "HEAD") != "main":
        raise RuntimeError("Installation requires branch main")
    if git("status", "--porcelain", "--untracked-files=all"):
        raise RuntimeError("Installation requires a clean checkout")
    if dry_run:
        print(f"Would fast-forward main to {target}.", file=sys.stderr)
        return head
    require_real_home()
    try:
        git("merge", "--ff-only", "--no-autostash", "--no-overwrite-ignore", upstream)
    except RuntimeError:
        # A failed Git ref update can leave the target tree checked out.
        if (git("rev-parse", "HEAD") == head
                and not git("diff", "--cached", "--name-only", target, "--")):
            git("read-tree", "-m", "-u", target, head)
        raise
    if git("rev-parse", "HEAD") != target:
        raise RuntimeError(refusal)
    print(f"Fast-forwarded main to {target}.", flush=True)
    if __name__ == "__main__" and git("diff", "--name-only", head, target, "--", "install_coordinator.py"):
        os.execv(sys.executable, [sys.executable, "-I", __file__, *sys.argv[1:]])
    return target


def manifest_hashes(checkout: Path) -> dict[str, str]:
    root = checkout / "coordinator"
    arms = json.loads((root / "config" / "factory.json").read_text())["arms"]
    return {
        arm: hashlib.sha256(b"".join((root / name).read_bytes() for name in names)).hexdigest()
        for arm, names in arms.items()
    }


def converge_jobs(
    home: Path, holds: dict, jobs: dict[str, Path], changed: set[Path],
    *, dry_run: bool = False, revive_disabled: str | None = None,
    mutations: dict[str, set[str]] | None = None,
) -> dict[str, list[str]] | None:
    uid = os.getuid()
    if home.resolve() != Path(pwd.getpwuid(uid).pw_dir).resolve():
        return None
    require_real_home()
    domain = f"gui/{uid}"

    def launchctl(labels: str, *args: str) -> str:
        try:
            return subprocess.run(["launchctl", *args], check=True, capture_output=True,
                                  text=True, timeout=15).stdout
        except subprocess.CalledProcessError as exc:
            detail = (exc.stderr or exc.stdout or str(exc)).strip()
        except (OSError, subprocess.TimeoutExpired) as exc:
            detail = str(exc)
        raise RuntimeError(f"launchctl {args[0]} for {labels}: {detail}")

    protected = {label for label in jobs if label in RETIRED_JOBS or label in holds}
    for label in sorted(protected):
        reason = holds[label]["reason"] if label in holds else "retired"
        print(f"held: {label} ({reason})", file=sys.stderr if dry_run else sys.stdout)
    active = {label: plist for label, plist in jobs.items() if label not in protected}
    loaded, disabled = set(), set()
    if active:
        labels = ", ".join(active)
        listing = [line.split(maxsplit=2) for line in launchctl(labels, "list").splitlines() if line.strip()]
        if listing[:1] != [["PID", "Status", "Label"]] or any(len(row) != 3 for row in listing):
            raise RuntimeError(f"launchctl list for {labels}: invalid output")
        loaded = {row[2] for row in listing[1:]}
        rows = launchctl(labels, "print-disabled", domain).strip().splitlines()
        entries = [re.fullmatch(r'\s*"([^"]+)"\s*=>\s*(enabled|disabled|true|false)', row) for row in rows[1:-1]]
        if rows[:1] != ["disabled services = {"] or rows[-1].strip() != "}" or None in entries:
            raise RuntimeError(f"launchctl print-disabled for {labels}: invalid output")
        disabled = {entry[1] for entry in entries if entry and entry[2] in ("disabled", "true")}

    flagged = [label for label in active if label in disabled and label != revive_disabled]
    loads = [label for label in active if label not in loaded and label not in flagged]
    reloads = [label for label, plist in active.items() if label in loaded and label not in flagged and plist in changed]
    plan = {"would_load": loads, "would_flag": flagged, "would_reload": reloads}
    if dry_run:
        return plan
    actions = 0
    for label, plist in active.items():
        if label in flagged:
            print(f"DISABLED WITHOUT HOLD: {label}", file=sys.stderr)
            continue
        revive = label in disabled
        service = f"{domain}/{label}"
        record = mutations.setdefault(label, set()) if mutations is not None else None
        if revive:
            launchctl(label, "enable", service)
            if record is not None:
                record.add("enabled")
        try:
            if label in loads:
                if record is not None:
                    record.add("loaded")
                launchctl(label, "bootstrap", domain, str(plist))
                note = f"Loaded the launchd job {label}."
            elif label in reloads:
                if record is not None:
                    record.add("reload_attempted")
                note = reload_job(label, plist, uid)
                if note.startswith("Refused to reload"):
                    raise RuntimeError(note)
                if record is not None:
                    record.add("reloaded")
            elif revive:
                note = f"Enabled the loaded launchd job {label}."
            else:
                continue
        except RuntimeError as exc:
            if revive:
                try:
                    launchctl(label, "disable", service)
                    if record is not None:
                        record.discard("enabled")
                except RuntimeError as rollback:
                    raise RuntimeError(f"{exc}. Could not restore disabled state: {rollback}") from rollback
            raise
        print(note)
        actions += 1
    print(f"{actions} job actions")
    return plan


def install(
    checkout: Path,
    dry_run: bool,
    home: Path | None = None,
    coordinator: Path | None = None,
    overwrite_local_mods: bool = False,
    revive_disabled: str | None = None,
) -> None:
    source_sha = require_main_source(checkout, dry_run=dry_run)
    require_real_home()
    home = home or Path.home()
    coordinator = coordinator or coordinator_dir(home)
    tickets = home / ".coordinator/tickets.json"
    initial_tickets = read_regular(tickets)
    wanted: list[tuple[Path, bytes, int]] = []
    pending = changes(checkout, home, coordinator, out_wanted=wanted)
    state = home / ".local/state/mac-ops"
    receipt_target = state / RECEIPT_NAME
    # Validate the receipt before any installation writes, even on a no-op.
    read_regular(receipt_target)
    recorded = recorded_mod_hashes(home)
    kept: list[Path] = []
    if not overwrite_local_mods:
        pending, kept = split_local_mods(pending, home, recorded)
    mod_hashes = {
        **recorded,
        **{
            str(target): digest(source.read_bytes())
            for source, target, _ in plan(checkout, home)
            if target.is_relative_to(home / MODS_DIR) and target not in kept
        },
    }
    rendered = render_plists(checkout, home)
    jobs = {label: target for data, target in rendered
            if (label := plist_label(data)) and label.startswith("dev.coordinator.")}
    if revive_disabled is not None and revive_disabled not in jobs:
        raise RuntimeError(f"Unknown coordinator job for --revive-disabled: {revive_disabled}")
    holds_path = home / ".coordinator/job-holds.json"
    saved_holds = read_regular(holds_path)
    holds = json.loads(saved_holds[0]) if saved_holds else {}
    if not isinstance(holds, dict) or any(not isinstance(entry, dict) or not isinstance(entry.get("reason"), str)
                                          for entry in holds.values()):
        raise RuntimeError(f"Invalid job holds: {holds_path}")
    changed_jobs = changed_launchd_jobs(pending)
    changed_plists = {target for _, target in changed_jobs}

    def finish_jobs() -> None:
        job_plan = converge_jobs(home, holds, jobs, changed_plists, revive_disabled=revive_disabled)
        for note in reload_jobs(home, [(label, target) for label, target in changed_jobs
                                       if job_plan is None or label not in jobs]):
            print(note)
        if job_plan and job_plan["would_flag"]:
            raise RuntimeError("Disabled coordinator jobs require --revive-disabled")

    if dry_run:
        job_plan = converge_jobs(home, holds, jobs, changed_plists, dry_run=True, revive_disabled=revive_disabled)
        print(json.dumps(
            {
                "action": "coordinator",
                "would_write": [str(t) for t, _, _ in pending],
                "kept_local": [str(t) for t in kept],
                "would_retire": [str(path) for path in retired_plists(home) + retired_pi_files(home)],
                "would_archive": [str(path) for path in old_list_files(home)],
                "would_reload": [
                    label or str(target)
                    for label, target in changed_jobs
                    if job_plan is None or label not in jobs or label in job_plan["would_reload"]
                ],
                "would_load": (job_plan or {}).get("would_load", []),
                "would_flag": (job_plan or {}).get("would_flag", []),
                "overnight_root": str(overnight_root(coordinator)),
                "would_create": [
                    str(d) for d in overnight_dirs(coordinator) if not d.is_dir()
                ],
            },
            indent=2,
        ))
        return
    for note in retire_jobs(home):
        print(note)
    for note in retire_pi_files(home):
        print(note)
    for path in archive_model_lists(home):
        print(f"Archived model list: {path}")
    created, _refused = ensure_log_dirs(log_dirs(rendered), home)
    for directory in created:
        print(f"Created log directory: {directory}")
    for directory in ensure_overnight_dirs(coordinator, home):
        print(f"Created overnight directory: {directory}")
    if not coordinator.is_dir():
        print(
            f"Warning: coordinator folder {coordinator} does not exist. "
            "The overnight layout was not created. Point the installer at "
            "one with --coordinator-dir."
        )
    for pid in manual_monitors():
        print(
            f"Warning: a hand-started turn-cap monitor is running (pid {pid}). "
            f"Stop it so only one monitor runs: kill {pid}"
        )
    for target in kept:
        print(f"Kept local edit: {target}")
    if not pending and mod_hashes == recorded:
        require_healthy(home)
        print("Wrote 0 coordinator files. Already in sync and healthy.")
        finish_jobs()
        return
    transaction = time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex
    backups = state / "coordinator-backups" / transaction
    # Reserve a unique transaction using the same no-follow directory walk.
    with safe_parent(backups / "manifest.json", create=True):
        pass
    print(f"Backup transaction: {backups}", flush=True)
    bin_state: list | None = None
    migrated = False
    try:
        use_atomic = os.environ.get(ATOMIC_FLAG, "1").strip().lower() not in FLAG_OFF
        if use_atomic and any(bin_link_target(t, home) is not None for t, _, _ in pending):
            bin_state = [None, [], False]
            migrated = install_bin_atomic(home, [i for i in wanted if bin_link_target(i[0], home) is not None], backups, bin_state)
        if not migrated:
            for target, data, mode in ([i for i in pending if bin_link_target(i[0], home) is None] if use_atomic else pending):
                if target == tickets:
                    current_tickets = read_regular(tickets)
                    initial_data = initial_tickets[0] if initial_tickets is not None else None
                    current_data = current_tickets[0] if current_tickets is not None else None
                    if current_data != initial_data:
                        raise RuntimeError("tickets.json changed during install. Run install again.")
                write(target, data, mode, backups, home)
            receipt = {
                "checkout": str(checkout),
                "source_sha": source_sha,
                "installed_at": time.time(),
                "written": [str(t) for t, _, _ in pending],
                "mod_hashes": mod_hashes,
                "manifest": manifest_hashes(checkout),
                "backups": str(backups),
            }
            write(receipt_target, json.dumps(receipt).encode(), 0o600, backups)
        require_healthy(home)
    except (OSError, ValueError, RuntimeError) as exc:
        rb_errors = []
        if bin_state and bin_state[0] and bin_state[2]:
            try:
                atomic_symlink(home / BIN_RELEASES / "current", bin_state[0], allow_link="*")
            except (OSError, ValueError) as rb_exc:
                rb_errors.append(f"current restore: {rb_exc}")
        try:
            restore_files(backups, home)
        except (OSError, ValueError, RuntimeError) as rb_exc:
            rb_errors.append(str(rb_exc))
        if bin_state and not bin_state[0] and bin_state[2]:
            try:
                with safe_parent(home / BIN_RELEASES / "current", allow_link="*") as p:
                    with contextlib.suppress(FileNotFoundError):
                        os.unlink("current", dir_fd=p)
            except (OSError, ValueError) as rb_exc:
                rb_errors.append(f"current unlink: {rb_exc}")
        for rel_path in (bin_state[1] if bin_state else ()):
            shutil.rmtree(rel_path, ignore_errors=True)
        if rb_errors:
            raise RuntimeError(f"{exc}; rollback incomplete: {'; '.join(rb_errors)}") from exc
        raise RuntimeError(f"{exc}; replaced files rolled back") from exc
    if migrated:
        print(f"Migrated ~/.local/bin to atomic release links; re-run install to apply the new revision. Backups: {backups}")
        return
    if bin_state is not None:
        with contextlib.suppress(FileNotFoundError), safe_parent(home / BIN_RELEASES / ".migrated-at") as p:
            os.unlink(".migrated-at", dir_fd=p)
    print(f"Wrote {len(pending)} coordinator files. Backups: {backups}")
    finish_jobs()


def coordinator_session(home: Path, terminal: str | None = None) -> dict | None:
    """The running Coordinator pi session (Herdr terminal t56 by default) and its start time, read from ps."""
    terminal = terminal or os.environ.get("COORD_SESSION_TERMINAL", "t56")
    pids = subprocess.run(["pgrep", "-f", f"HC_TERMINAL_ID={terminal}( |$)"], capture_output=True, text=True).stdout.split()
    for pid in pids:
        if subprocess.run(["ps", "-o", "comm=", "-p", pid], capture_output=True, text=True).stdout.strip() != "pi":
            continue
        started = subprocess.run(["ps", "-p", pid, "-o", "lstart="], capture_output=True, text=True).stdout.strip()
        try:
            return {"terminal": terminal, "pid": int(pid), "started": time.mktime(time.strptime(started, "%a %b %d %H:%M:%S %Y"))}
        except ValueError:
            return None
    return None


def session_behind(home: Path, session: dict | None, loaded: list[Path] | None = None) -> dict:
    """Installed files the Coordinator session loads that changed after it started (symlinks followed).
    Record only: the session is never told, reloaded or restarted from here (Shyam, 2026-12-02)."""
    if not session:
        return {"running": False, "behind": None, "newer": []}
    root = home / ".pi/agent-coordinator"
    newer = []
    for path in sorted(set(loaded if loaded is not None else root.rglob("*"))):
        try:
            if path.is_file() and path.stat().st_mtime > session["started"]:
                newer.append(str(path.relative_to(root)))
        except OSError:
            continue
    return {"running": True, **session, "behind": bool(newer), "newer": newer}


def verify(checkout: Path, home: Path | None = None, coordinator: Path | None = None,
           main_ref: str = "refs/remotes/origin/main", fetch: bool = True, session=coordinator_session) -> dict:
    """Verify installed files against origin/main and read the coordinator jobs from launchd."""
    home = home or Path.home()

    def git(*args: str) -> str:
        return subprocess.check_output(
            ["git", "-C", str(checkout), *args],
            stderr=subprocess.PIPE, text=True, timeout=60,
        ).strip()

    def launchctl(*args: str) -> str:
        try:
            return subprocess.run(["launchctl", *args], check=True, capture_output=True, text=True, timeout=15).stdout
        except subprocess.CalledProcessError as exc:
            detail = (exc.stderr or exc.stdout or str(exc)).strip()
        except (OSError, subprocess.TimeoutExpired) as exc:
            detail = str(exc)
        raise RuntimeError(f"launchctl {' '.join(args)}: {detail}")

    try:
        if fetch:
            git("fetch", "-q", "origin", "+refs/heads/main:refs/remotes/origin/main")
        main_sha = git("rev-parse", "--verify", "--end-of-options", f"{main_ref}^{{commit}}")
        checkout_sha = git("rev-parse", "HEAD")
        with tempfile.TemporaryDirectory(prefix="mac-ops-verify-") as directory:
            snapshot = Path(directory)
            archive = snapshot / "main.tar"
            archive_paths = ["coordinator", WORKTREE_SCAN_DIR]
            for proof_rel in (SELFTEST_PROOF_PATH, *(rel for _, rel in SELFTEST_HELPER_PROOFS)):
                if git("ls-tree", "-r", "--name-only", main_sha, "--", proof_rel):
                    archive_paths.append(proof_rel)
            git("archive", "--format=tar", "--output", str(archive), main_sha,
                "--", *archive_paths)
            subprocess.run(
                ["tar", "-xf", str(archive), "-C", directory],
                capture_output=True, check=True, timeout=60,
            )
            pending = changes(snapshot, home, coordinator)
            key_drift = config_key_drift(snapshot, home)
            labels = sorted(set(RETIRED_JOBS) | {
                label for data, _ in render_plists(snapshot, home)
                if (label := plist_label(data)) and label.startswith("dev.coordinator.")
            })
            pi = home / ".pi/agent-coordinator"
            loaded = [t for _, t, _ in plan(snapshot, home) if t.is_relative_to(pi)] + [pi / "AGENTS.md"]
    except subprocess.SubprocessError as exc:
        raise RuntimeError("Cannot render installer files from origin/main") from exc

    _, kept = split_local_mods(pending, home, recorded_mod_hashes(home))
    differ = sorted([str(t) for t, _, _ in pending] + key_drift)
    target = home / ".local/state/mac-ops" / RECEIPT_NAME
    saved = read_regular(target)
    receipt = json.loads(saved[0]) if saved is not None else {}
    loaded_jobs = disabled_jobs = held_jobs = None
    jobs_error = None
    try:
        saved_holds = read_regular(home / ".coordinator/job-holds.json")
        holds = json.loads(saved_holds[0]) if saved_holds else {}
        if not isinstance(holds, dict) or any(not isinstance(entry, dict) or not isinstance(entry.get("reason"), str)
                                              for entry in holds.values()):
            raise ValueError("Invalid job holds: expected a reason for each label")
        held_jobs = holds.keys()
        require_real_home()
        listing = [line.split(maxsplit=2) for line in launchctl("list").splitlines() if line.strip()]
        if listing[:1] != [["PID", "Status", "Label"]] or any(len(row) != 3 for row in listing):
            raise ValueError("launchctl list: invalid output")
        loaded_jobs = {row[2] for row in listing[1:]}
        rows = launchctl("print-disabled", f"gui/{os.getuid()}").strip().splitlines()
        entries = [re.fullmatch(r'\s*"([^"]+)"\s*=>\s*(enabled|disabled|true|false)', row) for row in rows[1:-1]]
        if rows[:1] != ["disabled services = {"] or rows[-1].strip() != "}" or None in entries:
            raise ValueError("launchctl print-disabled: invalid output")
        disabled_jobs = {entry[1] for entry in entries if entry and entry[2] in ("disabled", "true")}
    except (OSError, RuntimeError, ValueError) as exc:
        jobs_error = str(exc)
    jobs = {
        label: {"loaded": label in loaded_jobs if loaded_jobs is not None else None,
                "disabled": label in disabled_jobs if disabled_jobs is not None else None,
                "held": label in held_jobs if held_jobs is not None else None,
                "retired": label in RETIRED_JOBS}
        for label in labels
    }
    bad_labels = [label for label, job in jobs.items() if jobs_error is not None or
                  (job["loaded"] if job["retired"] else not job["held"] and (not job["loaded"] or job["disabled"]))]
    jobs_ok = jobs_error is None and not bad_labels
    jobs_bad = {"count": len(bad_labels), "labels": bad_labels}
    files_match = not differ
    matched = files_match and checkout_sha == main_sha and jobs_ok
    installed = main_sha if files_match else receipt.get("verified_sha") or receipt.get("source_sha")
    installed_basis = "measured" if files_match else "receipt"
    if matched and saved is not None and receipt.get("verified_sha") != main_sha:
        atomic_write(target, json.dumps({**receipt, "verified_sha": main_sha, "verified_at": time.time()}).encode(), 0o600)
    live = session_behind(home, session(home), loaded)
    result = {"main_sha": main_sha, "checkout_sha": checkout_sha, "installed_sha": installed, "match": matched,
              "installed_basis": installed_basis, "jobs": jobs, "jobs_ok": jobs_ok,
              "jobs_bad": jobs_bad, "jobs_error": jobs_error,
              "differ": differ, "kept_local": sorted(str(t) for t in kept), "coordinator_session": live}
    try:
        sys.path.insert(0, str(checkout / "coordinator/tools"))
        import journal
        journal.emit("install_verified", "install_coordinator", main_sha=main_sha, installed_sha=installed,
                     match=matched, differ=len(differ), session_behind=live["behind"],
                     jobs_bad=jobs_bad, jobs_error=jobs_error, installed_basis=installed_basis,
                     data={"differ": differ[:20], "checkout_sha": checkout_sha, "session": live})
    except Exception as exc:  # the verdict still prints and sets the exit code
        print(f"install verify: journal row not written: {exc}", file=sys.stderr)
    return result


def flatten_keys(node: dict, prefix: str = "") -> dict:
    flat = {}
    for key, value in node.items():
        path = f"{prefix}{key}"
        if isinstance(value, dict):
            flat.update(flatten_keys(value, f"{path}."))
        else:
            flat[path] = value
    return flat


def config_key_drift(checkout: Path, home: Path) -> list[str]:
    live_config = read_regular(home / ".coordinator/tickets.json")
    if live_config is None:
        return []
    repo = flatten_keys(parse_tickets((checkout / "coordinator/config/tickets.json").read_bytes()))
    live = flatten_keys(parse_tickets(live_config[0]))
    return [
        path
        for path, value in repo.items()
        if path not in live
        or (path.startswith("repos.") and not path.endswith(".projectId") and live[path] != value)
    ]


def raise_walk_error(error: OSError) -> None:
    raise error


def unsourced_code(checkout: Path, coordinator: Path) -> list[str]:
    found = []
    for folder, dirs, files in os.walk(coordinator, onerror=raise_walk_error):
        dirs[:] = sorted(d for d in dirs if d not in DRIFT_SKIP_DIRS and not d.startswith("."))
        for name in sorted(files):
            if not name.endswith(DRIFT_CODE_SUFFIXES):
                continue
            if any(fnmatch.fnmatch(name, pattern) for pattern in LOCAL_ONLY_CODE):
                continue
            relative = (Path(folder) / name).relative_to(coordinator)
            if not (checkout / "coordinator" / relative).is_file():
                found.append(str(relative))
    return found


def status(checkout: Path, coordinator: Path | None = None, smoke: bool = True) -> None:
    home = Path.home()
    coordinator = coordinator or coordinator_dir(home)
    pending = changes(checkout, home, coordinator)
    _, kept = split_local_mods(pending, home, recorded_mod_hashes(home))
    missing = [d for d in overnight_dirs(coordinator) if not d.is_dir()]
    retired = (
        [str(path) for path in retired_plists(home)]
        + [str(path) for path in retired_files(coordinator)]
        + [str(path) for path in retired_pi_files(home)]
    )
    unsourced = unsourced_code(checkout, coordinator)
    checks = smoke_checks(home) if smoke else []
    print(
        json.dumps(
            {
                "in_sync": not pending and not missing and not retired and not unsourced,
                "healthy": all(check["healthy"] for check in checks),
                "smoke_checks": checks,
                "differs": [str(t) for t, _, _ in pending],
                "config_key_drift": config_key_drift(checkout, home),
                "kept_local": [str(t) for t in kept],
                "locally_owned": [
                    str(home / ".coordinator" / name)
                    for name in LOCAL_CONFIG_FILES
                    if (home / ".coordinator" / name).exists()
                ],
                "overnight_root": str(overnight_root(coordinator)),
                "overnight_missing": [str(d) for d in missing],
                "retired_jobs": list(RETIRED_JOBS),
                "retired_leftovers": retired,
                "unsourced_code": unsourced,
            },
            indent=2,
        )
    )
    if unsourced:
        sys.exit(1)


def v2_retired_jobs(checkout: Path, home: Path | None = None) -> tuple[str, ...]:
    """Return every legacy coordinator launchd label that v2 cutover unloads and removes."""
    labels = set(V2_RETIRED_JOBS)
    folder = checkout / "coordinator/launchd"
    if folder.is_dir():
        for src in folder.glob("*.plist"):
            label = plist_label(src.read_bytes())
            if label and label.startswith("dev.coordinator.") and label not in V2_JOBS:
                labels.add(label)
    if home is not None:
        agents = home / "Library/LaunchAgents"
        if agents.is_dir():
            for path in agents.glob("dev.coordinator.*.plist"):
                stem = path.stem
                if stem not in V2_JOBS:
                    labels.add(stem)
    labels.difference_update(V2_JOBS)
    return tuple(sorted(labels))


def v2_plan(checkout: Path, home: Path) -> list[tuple[Path, Path, int]]:
    """Build the install plan for Harness v2 (compiled coord binary + ACP supervisor + config + kept tools)."""
    root = checkout / "coordinator"
    coord_bin = root / "core-ts/dist/coord"
    if not coord_bin.is_file():
        raise RuntimeError(
            f"Missing compiled coord binary: {coord_bin} (build with: cd coordinator/core-ts && bun build --compile src/cli.ts --outfile dist/coord)"
        )
    lib_root = home / V2_LIB_DIR / "coordinator"
    items: list[tuple[Path, Path, int]] = [(coord_bin, home / ".local/bin/coord", 0o755)]
    acp_root = root / "acp"
    if acp_root.is_dir():
        for src in sorted(acp_root.rglob("*.py")):
            if src.is_file() and "__pycache__" not in src.parts:
                mode = 0o755 if src == acp_root / "acp_supervisor.py" else 0o644
                items.append((src, lib_root / "acp" / src.relative_to(acp_root), mode))
    acp_cfg = root / "config/acp_runners.json"
    if acp_cfg.is_file():
        items.append((acp_cfg, lib_root / "config/acp_runners.json", 0o644))
    models = root / "models.json"
    if models.is_file():
        items.append((models, home / ".coordinator/models.json", 0o644))
    runners_cfg = root / "config/runners.json"
    if runners_cfg.is_file():
        items.append((runners_cfg, home / ".coordinator/runners.json", 0o644))
    tickets = root / "config/tickets.json"
    if tickets.is_file() and not (home / ".coordinator/tickets.json").exists():
        items.append((tickets, home / ".coordinator/tickets.json", 0o644))
    rules = root / "config/AGENT-RULES.md"
    if rules.is_file():
        items.append((rules, home / ".coordinator/AGENT-RULES.md", 0o644))
    items += tools_plan(checkout, home)
    m1_health = checkout / M1_HEALTH_SCRIPT
    if m1_health.is_file():
        items.append((m1_health, home / ".local/bin/emit-m1-health", 0o755))
    return items


def render_v2_plists(home: Path, *, interval: int = V2_TICK_INTERVAL, checkout: Path | None = None) -> list[tuple[bytes, Path]]:
    """Render the Harness v2 launchd jobs (compiled `coord tick` + acp-supervisor + m1-health)."""
    if isinstance(interval, bool) or not isinstance(interval, int) or interval < 10:
        raise ValueError(f"v2 tick interval must be an integer >= 10, got {interval!r}")
    coord_bin = str(home / ".local/bin/coord")
    log_path = str(home / "Library/Logs/coordinator/v2-tick.log")
    payload = {
        "Label": V2_TICK_JOB,
        "ProgramArguments": [coord_bin, "tick"],
        "StartInterval": interval,
        "RunAtLoad": True,
        "EnvironmentVariables": {
            "HOME": str(home),
            "PATH": f"{home / '.local/bin'}:{home / '.bun/bin'}:/opt/homebrew/bin:/usr/bin:/bin",
        },
        "StandardOutPath": log_path,
        "StandardErrorPath": log_path,
    }
    plists = [(plistlib.dumps(payload, fmt=plistlib.FMT_XML), home / "Library/LaunchAgents" / f"{V2_TICK_JOB}.plist")]
    root = checkout or Path(__file__).resolve().parent
    for job_name in (ACP_SUPERVISOR_JOB, M1_HEALTH_JOB):
        job_src = root / f"coordinator/launchd/{job_name}.plist"
        if job_src.is_file():
            plists.append((job_src.read_bytes().replace(HOME_TOKEN.encode(), escape(str(home)).encode()), home / "Library/LaunchAgents" / job_src.name))
    return plists


def _gh_shim_or_existing(checkout: Path, home: Path) -> tuple[Path, bytes, int] | None:
    shim = shim_item(checkout, home, os.environ.get("PATH", ""))
    if shim is not None:
        return shim
    target = home / ".local/bin/gh"
    if target.is_symlink():
        try:
            raw = os.readlink(target)
        except OSError:
            return None
        if raw == bin_link_target(target, home):
            cur = read_regular(target, home)
            if cur is not None:
                return target, cur[0], stat.S_IMODE(cur[1].st_mode)
    return None


def v2_changes(
    checkout: Path,
    home: Path,
    *,
    interval: int = V2_TICK_INTERVAL,
    out_wanted: list[tuple[Path, bytes, int]] | None = None,
) -> list[tuple[Path, bytes, int]]:
    wanted = [(target, src.read_bytes(), mode) for src, target, mode in v2_plan(checkout, home)]
    wanted += [(target, data, 0o644) for data, target in render_v2_plists(home, interval=interval, checkout=checkout)]
    shim = _gh_shim_or_existing(checkout, home)
    if shim is not None:
        wanted.append(shim)
    if out_wanted is not None:
        out_wanted.extend(wanted)
    pending = []
    for target, data, mode in wanted:
        current = read_regular(target, home)
        if current is None or current[0] != data or stat.S_IMODE(current[1].st_mode) != mode:
            pending.append((target, data, mode))
    return pending


def _seed_if_missing(target: Path, data: bytes, mode: int, backups: Path) -> bool:
    """Atomically create target only when absent so concurrent writers are never overwritten."""
    with safe_parent(target, create=True) as parent:
        name = f".mac-ops-seed-{uuid.uuid4().hex}"
        fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=parent)
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(data)
                stream.flush()
                os.fchmod(stream.fileno(), mode)
                os.fsync(stream.fileno())
            try:
                os.link(name, target.name, src_dir_fd=parent, dst_dir_fd=parent)
            except FileExistsError:
                return False
            manifest_path = backups / "manifest.json"
            saved = read_regular(manifest_path)
            manifest = json.loads(saved[0]) if saved is not None else {"version": 1, "files": []}
            if not any(entry["path"] == str(target) for entry in manifest["files"]):
                manifest["files"].append({"path": str(target), "backup": None})
                atomic_write(manifest_path, json.dumps(manifest, indent=2).encode(), 0o600)
            return True
        finally:
            with contextlib.suppress(FileNotFoundError):
                os.unlink(name, dir_fd=parent)


def drive_targets(home: Path, coordinator: Path | None = None) -> set[str]:
    """Return the exact script paths belonging to this coordinator's legacy drive.py."""
    coord = coordinator or coordinator_dir(home)
    script = coord / "drive.py"
    return {str(script), str(script.resolve())}


def _is_drive_argv(args: str, target_paths: set[str]) -> bool:
    try:
        argv = shlex.split(args)
    except ValueError:
        argv = args.split()
    if len(argv) < 2 or not Path(argv[0]).name.lower().startswith("python"):
        return False
    idx = 1
    while idx < len(argv):
        tok = argv[idx]
        if tok in ("-c", "-m", "-"):
            return False
        if tok == "--":
            idx += 1
            break
        if tok in ("-W", "-X"):
            idx += 2
            continue
        if tok.startswith("-"):
            idx += 1
            continue
        break
    if idx >= len(argv):
        return False
    script = argv[idx]
    if script in target_paths:
        return True
    try:
        return str(Path(script).resolve()) in target_paths
    except OSError:
        return False


def _pid_matches_drive(pid: int, target_paths: set[str]) -> bool:
    output = run_quiet(["ps", "-p", str(pid), "-o", "args="])
    if not output:
        return False
    lines = [line.strip() for line in output.splitlines() if line.strip()]
    return bool(lines) and _is_drive_argv(lines[0], target_paths)


def drive_pids(home: Path | None = None, coordinator: Path | None = None) -> list[int]:
    """Return PIDs of running legacy drive.py processes matching the exact coordinator path."""
    home = home or Path.home()
    targets = drive_targets(home, coordinator)
    output = run_quiet(["ps", "-eo", "pid=,args="])
    if output is None:
        return []
    me = os.getpid()
    pids: list[int] = []
    for line in output.splitlines():
        parts = line.strip().split(None, 1)
        if len(parts) != 2 or not parts[0].isdigit():
            continue
        pid = int(parts[0])
        if pid != me and _is_drive_argv(parts[1], targets):
            pids.append(pid)
    return pids


def stop_drive_processes(
    home: Path, coordinator: Path | None = None, *, timeout: float = 5.0
) -> tuple[list[str], list[int]]:
    """Revalidate and stop legacy drive.py processes on real home with bounded exit verification."""
    pids = drive_pids(home, coordinator)
    if not pids:
        return [], []
    if not is_real_home(home):
        return [f"Left drive.py pid {pid} alone: this is not the real home." for pid in pids], []
    targets = drive_targets(home, coordinator)
    notes: list[str] = []
    signaled: list[int] = []
    for pid in pids:
        if not _pid_matches_drive(pid, targets):
            notes.append(f"Skipped pid {pid}: process no longer matches legacy drive.py.")
            continue
        try:
            os.kill(pid, signal.SIGTERM)
            signaled.append(pid)
            notes.append(f"Signaled legacy drive.py pid {pid}.")
        except ProcessLookupError:
            notes.append(f"Legacy drive.py pid {pid} already exited.")
        except OSError as exc:
            notes.append(f"Could not stop legacy drive.py pid {pid}: {exc}")
            signaled.append(pid)
    deadline = time.monotonic() + timeout
    remaining = list(signaled)
    while remaining:
        remaining = [pid for pid in remaining if _pid_matches_drive(pid, targets)]
        if not remaining or time.monotonic() >= deadline:
            break
        time.sleep(0.1)
    for pid in remaining:
        notes.append(f"Legacy drive.py pid {pid} is still running after SIGTERM.")
    return notes, remaining


def retire_v2_legacy_jobs(
    home: Path,
    labels: tuple[str, ...],
    *,
    timeout: float = 5.0,
    records: list[tuple[str, Path, bytes | None, bool]] | None = None,
) -> tuple[list[str], list[str], list[tuple[str, Path, bytes | None, bool]]]:
    """Unload legacy coordinator jobs for v2 cutover; keep plist if bootout fails."""
    notes: list[str] = []
    still_loaded: list[str] = []
    retired_records: list[tuple[str, Path, bytes | None, bool]] = [] if records is None else records
    live = is_real_home(home)
    uid = os.getuid()
    for label in labels:
        plist = retired_plist(label, home)
        try:
            has_plist = plist.is_file()
        except OSError as exc:
            notes.append(f"Could not inspect {plist}: {exc}")
            still_loaded.append(label)
            continue
        was_loaded = live and job_loaded(label)
        if not has_plist and not was_loaded:
            continue
        if was_loaded and not has_plist:
            notes.append(f"Cannot retire loaded job {label}: missing plist {plist} for rollback.")
            still_loaded.append(label)
            continue
        plist_bytes: bytes | None = None
        if has_plist:
            try:
                plist_bytes = plist.read_bytes()
            except OSError as exc:
                notes.append(f"Could not read {plist}: {exc}")
                still_loaded.append(label)
                continue
        recorded = False
        if not live:
            notes.append(f"Removed {plist}. The running job was left alone: this is not the real home.")
        elif was_loaded:
            code = run_status(["launchctl", "bootout", f"gui/{uid}/{label}"])
            if code == 0:
                retired_records.append((label, plist, plist_bytes, True))
                recorded = True
                released = job_released(label, uid, timeout)
            else:
                released = not job_loaded(label)
                if released:
                    retired_records.append((label, plist, plist_bytes, True))
                    recorded = True
            if not released or job_loaded(label):
                notes.append(
                    f"The retired job {label} is still loaded: launchctl "
                    f"bootout gui/{uid}/{label} did not unload it; preserved {plist}."
                )
                still_loaded.append(label)
                continue
            notes.append(f"Unloaded the retired job {label}.")
        else:
            notes.append(f"The retired job {label} was not loaded.")
        if has_plist:
            try:
                plist.unlink()
            except OSError as exc:
                notes.append(f"Could not remove {plist}: {exc}")
                still_loaded.append(label)
                continue
            notes.append(f"Removed the retired job's plist {plist}.")
            if not recorded:
                retired_records.append((label, plist, plist_bytes, was_loaded))
    return notes, still_loaded, retired_records


def _rollback_v2_handoff(
    home: Path,
    backups: Path | None,
    retired_records: list[tuple[str, Path, bytes | None, bool]],
    *,
    v2_mutations: set[str] | None = None,
    v2_plist: Path | None = None,
    v2_jobs_mutations: dict[str, set[str]] | None = None,
    v2_plists: dict[str, Path] | None = None,
    bin_state: list | None = None,
    removed_bin_links: list[tuple[Path, str]] | None = None,
    timeout: float = 5.0,
) -> list[str]:
    errors: list[str] = []
    live = is_real_home(home)
    uid = os.getuid()
    mut_map = {k: set(v) for k, v in v2_jobs_mutations.items() if v} if v2_jobs_mutations is not None else ({V2_TICK_JOB: set(v2_mutations)} if v2_mutations else {})
    plist_map = dict(v2_plists or {})
    if v2_plist is not None:
        plist_map.setdefault(V2_TICK_JOB, v2_plist)
    v2_still_loaded = False
    for lbl, jmuts in mut_map.items():
        if live and "loaded" in jmuts and _job_loaded_state(lbl) is not False:
            code = run_status(["launchctl", "bootout", f"gui/{uid}/{lbl}"])
            released = job_released(lbl, uid, timeout) if code == 0 else (_job_loaded_state(lbl) is False)
            if not released or _job_loaded_state(lbl) is not False:
                errors.append(f"could not unload {lbl}")
                if lbl == V2_TICK_JOB:
                    v2_still_loaded = True
    if bin_state and bin_state[0] and bin_state[2]:
        try:
            atomic_symlink(home / BIN_RELEASES / "current", bin_state[0], allow_link="*")
        except (OSError, ValueError) as exc:
            errors.append(f"current restore: {exc}")
    for link_path, raw_dest in reversed(removed_bin_links or ()):
        try:
            atomic_symlink(link_path, raw_dest, allow_link="*")
        except (OSError, ValueError) as exc:
            errors.append(f"restore {link_path}: {exc}")
    if backups is not None:
        try:
            restore_files(backups, home)
        except (OSError, ValueError, RuntimeError) as exc:
            errors.append(str(exc))
    if bin_state and not bin_state[0] and bin_state[2]:
        try:
            with safe_parent(home / BIN_RELEASES / "current", allow_link="*") as p:
                with contextlib.suppress(FileNotFoundError):
                    os.unlink("current", dir_fd=p)
        except (OSError, ValueError) as exc:
            errors.append(f"current unlink: {exc}")
    for rel_path in (bin_state[1] if bin_state else ()):
        shutil.rmtree(rel_path, ignore_errors=True)
    for lbl, jmuts in mut_map.items():
        if live and ("reload_attempted" in jmuts or "reloaded" in jmuts):
            plist_path = plist_map.get(lbl) or (home / "Library/LaunchAgents" / f"{lbl}.plist")
            if not plist_path.is_file():
                errors.append(f"restore {lbl}: missing plist {plist_path}")
            elif not job_loaded(lbl):
                code, err = run_status_text(["launchctl", "bootstrap", f"gui/{uid}", str(plist_path)])
                if code != 0 and not job_loaded(lbl):
                    errors.append(f"re-bootstrap {lbl}: {err}")
            elif "reloaded" in jmuts:
                note = reload_job(lbl, plist_path, uid)
                if note.startswith("Refused to reload"):
                    errors.append(note)
    restored_legacy: list[str] = []
    v2_conflict: str | None = f"{V2_TICK_JOB} still loaded" if v2_still_loaded else None
    for label, plist, plist_bytes, was_loaded in reversed(retired_records):
        if plist_bytes is not None:
            existing = None
            try:
                existing = read_regular(plist)
            except (OSError, ValueError):
                existing = None
            if existing is None or existing[0] != plist_bytes:
                try:
                    atomic_write(plist, plist_bytes, 0o644)
                except (OSError, ValueError) as exc:
                    errors.append(f"restore {plist}: {exc}")
                    continue
        if live and was_loaded:
            if v2_conflict is not None:
                errors.append(f"skipped re-bootstrap {label}: {v2_conflict}")
                continue
            if not plist.is_file():
                errors.append(f"re-bootstrap {label}: missing plist {plist}")
                continue
            if job_loaded(label) and not job_released(label, uid, timeout):
                errors.append(f"re-bootstrap {label}: bootout release still pending")
                continue
            v2_state = _job_loaded_state(V2_TICK_JOB)
            if v2_state is not False:
                v2_conflict = (
                    f"{V2_TICK_JOB} still loaded"
                    if v2_state is True
                    else f"could not verify {V2_TICK_JOB} is unloaded"
                )
                errors.append(f"skipped re-bootstrap {label}: {v2_conflict}")
                continue
            code, err = run_status_text(["launchctl", "bootstrap", f"gui/{uid}", str(plist)])
            if code != 0 and not job_loaded(label):
                errors.append(f"re-bootstrap {label}: {err}")
                continue
            restored_legacy.append(label)
            v2_after = _job_loaded_state(V2_TICK_JOB)
            if v2_after is not False:
                v2_conflict = (
                    f"{V2_TICK_JOB} still loaded"
                    if v2_after is True
                    else f"could not verify {V2_TICK_JOB} is unloaded"
                )
    if live and v2_conflict is not None and restored_legacy:
        for label in reversed(restored_legacy):
            code = run_status(["launchctl", "bootout", f"gui/{uid}/{label}"])
            released = job_released(label, uid, timeout) if code == 0 else (_job_loaded_state(label) is False)
            if not released or _job_loaded_state(label) is not False:
                errors.append(f"could not unload {label}: {v2_conflict}")
            else:
                errors.append(f"unloaded {label} after rollback conflict: {v2_conflict}")
    for lbl, jmuts in mut_map.items():
        if live and "enabled" in jmuts:
            code, err = run_status_text(["launchctl", "disable", f"gui/{uid}/{lbl}"])
            if code != 0:
                errors.append(f"re-disable {lbl}: {err}")
    return errors


def v2_smoke_checks(home: Path) -> list[dict]:
    """Verify the installed coord binary runs dry-run tick across all 10 axiomatic tiers."""
    coord_bin = home / ".local/bin/coord"
    with tempfile.TemporaryDirectory(prefix="mac-ops-v2-smoke-") as td:
        tmp = Path(td)
        probe = tmp / "events-smoke.jsonl"
        probe.write_text('{"v":1,"ts":1700000000.0,"event":"smoke","actor":"install_coordinator","data":{}}\n')
        command = [
            str(coord_bin), "tick", "--dry-run", "--offline-replay", "--json",
            "--journal", str(probe), "--decisions", str(tmp / "decisions.json"),
            "--owner-board", str(tmp / "owner.json"),
        ]
        try:
            result = subprocess.run(
                command, capture_output=True, text=True, timeout=30,
                env={**os.environ, "HOME": str(home)}, cwd=home,
            )
            error = result.stderr.strip()
            healthy = result.returncode == 0
            if healthy:
                try:
                    payload = json.loads(result.stdout)
                    healthy = (
                        isinstance(payload, dict)
                        and payload.get("dry_run") is True
                        and tuple(payload.get("tiers") or ()) == V2_TIERS
                    )
                except ValueError:
                    healthy = False
                if not healthy:
                    error = "coord tick --dry-run --json must report all 10 tiers"
            results = [{"command": command, "healthy": healthy, "returncode": result.returncode, "error": error}]
        except (OSError, subprocess.TimeoutExpired) as exc:
            return [{"command": command, "healthy": False, "error": str(exc)}]
    bin_dir = home / ".local/bin"
    tool_cmds: list[list[str]] = [
        ["/usr/bin/python3", str(bin_dir / "ticket"), "open", "--help"],
        ["/usr/bin/python3", str(bin_dir / "ticket"), "set", "--help"],
        ["/usr/bin/python3", "-c", "import sys; sys.path.insert(0, sys.argv[1]); import alarms; assert callable(alarms.board_update)", str(bin_dir)],
        ["/usr/bin/python3", "-c", "import sys; sys.path.insert(0, sys.argv[1]); import models; assert callable(models.pi_routes)", str(bin_dir)],
    ]
    sup_script = home / V2_LIB_DIR / "coordinator/acp/acp_supervisor.py"
    if sup_script.is_file():
        tool_cmds.append(["/usr/bin/python3", str(sup_script), "--help"])
    gh_bin = bin_dir / "gh"
    if gh_bin.is_symlink() or gh_bin.exists():
        tool_cmds.append([str(gh_bin), "--version"])
    smoke_env = {**os.environ, "HOME": str(home), "COORDINATOR_GH_VIA": "gateway"}
    for cmd in tool_cmds:
        try:
            res = subprocess.run(cmd, capture_output=True, text=True, timeout=30,
                                 env=smoke_env, cwd=home)
            results.append({"command": cmd, "healthy": res.returncode == 0,
                            "returncode": res.returncode, "error": res.stderr.strip()})
        except (OSError, subprocess.TimeoutExpired) as exc:
            results.append({"command": cmd, "healthy": False, "error": str(exc)})
    return results


def require_v2_healthy(home: Path) -> None:
    results = v2_smoke_checks(home)
    if not all(result["healthy"] for result in results):
        raise RuntimeError("Harness v2 smoke checks failed: " + json.dumps(results))


def _load_job_holds(home: Path) -> dict:
    holds_path = home / ".coordinator/job-holds.json"
    saved = read_regular(holds_path)
    holds = json.loads(saved[0]) if saved else {}
    if not isinstance(holds, dict) or any(
        not isinstance(entry, dict) or not isinstance(entry.get("reason"), str)
        for entry in holds.values()
    ):
        raise RuntimeError(f"Invalid job holds: {holds_path}")
    return holds


def install_v2(
    checkout: Path,
    dry_run: bool,
    home: Path | None = None,
    *,
    coordinator: Path | None = None,
    revive_disabled: str | None = None,
    interval: int = V2_TICK_INTERVAL,
) -> None:
    """Install Harness v2, load only dev.coordinator.v2.tick, and retire all old coordinator jobs."""
    source_sha = require_main_source(checkout, dry_run=dry_run)
    require_real_home()
    home = home or Path.home()
    coordinator = coordinator or coordinator_dir(home)
    tickets = home / ".coordinator/tickets.json"
    wanted: list[tuple[Path, bytes, int]] = []
    pending = v2_changes(checkout, home, interval=interval, out_wanted=wanted)
    wanted_bin = [i for i in wanted if bin_link_target(i[0], home) is not None]
    retired_links = retired_bin_links(home, {t for t, _, _ in wanted_bin})
    state = home / ".local/state/mac-ops"
    receipt_target = state / RECEIPT_NAME
    read_regular(receipt_target)
    rendered = render_v2_plists(home, interval=interval, checkout=checkout)
    jobs = {lbl: target for data, target in rendered if (lbl := plist_label(data))}
    retired = v2_retired_jobs(checkout, home)
    if revive_disabled is not None and revive_disabled not in jobs:
        raise RuntimeError(f"Unknown coordinator job for --revive-disabled: {revive_disabled}")
    holds = _load_job_holds(home)
    changed_jobs = changed_launchd_jobs(pending)
    changed_plists = {target for _, target in changed_jobs}
    preflight = converge_jobs(home, holds, jobs, changed_plists, dry_run=True, revive_disabled=revive_disabled)

    if dry_run:
        would_retire = [str(p) for label in retired if (p := retired_plist(label, home)).is_file()]
        print(json.dumps({
            "action": "coordinator-v2",
            "v2_job": V2_TICK_JOB,
            "would_write": [str(t) for t, _, _ in pending],
            "would_retire_bin_links": [str(p) for p in retired_links],
            "would_retire": would_retire,
            "retired_jobs": list(retired),
            "would_stop_drive": drive_pids(home, coordinator) if is_real_home(home) else [],
            "would_reload": (preflight or {}).get("would_reload", []),
            "would_load": (preflight or {}).get("would_load", []),
            "would_flag": (preflight or {}).get("would_flag", []),
        }, indent=2))
        return

    for lbl in jobs:
        if lbl in holds:
            raise RuntimeError(f"Cannot cut over to {lbl}: job is held ({holds[lbl]['reason']})")
    if preflight and preflight["would_flag"]:
        raise RuntimeError("Disabled coordinator jobs require --revive-disabled")

    created, _refused = ensure_log_dirs(log_dirs(rendered), home)
    for directory in created:
        print(f"Created log directory: {directory}")
    backups: Path | None = None
    retired_records: list[tuple[str, Path, bytes | None, bool]] = []
    written: list[str] = []
    v2_mutations: dict[str, set[str]] = {}
    bin_state: list | None = None
    migrated = False
    removed_bin_links: list[tuple[Path, str]] = []
    for lbl, j_plist in jobs.items():
        if is_real_home(home) and job_loaded(lbl) and j_plist in changed_plists and not j_plist.is_file():
            raise RuntimeError(f"Cannot replace loaded {lbl}: missing plist {j_plist} for rollback")
    try:
        if pending or retired_links:
            transaction = time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex
            backups = state / "coordinator-backups" / transaction
            with safe_parent(backups / "manifest.json", create=True):
                pass
            print(f"Backup transaction: {backups}", flush=True)
            use_atomic = os.environ.get(ATOMIC_FLAG, "1").strip().lower() not in FLAG_OFF
            pending_bin = [i for i in pending if bin_link_target(i[0], home) is not None]
            pending_other = [i for i in pending if bin_link_target(i[0], home) is None]
            if use_atomic and wanted_bin and (pending_bin or retired_links):
                bin_state = [None, [], False]
                migrated = install_bin_atomic(home, wanted_bin, backups, bin_state)
                if not migrated:
                    written.extend(str(t) for t, _, _ in pending_bin)
            if not migrated:
                for link_path in retired_links:
                    raw_dest = os.readlink(link_path)
                    with safe_parent(link_path, allow_link=raw_dest) as parent:
                        os.unlink(link_path.name, dir_fd=parent)
                    removed_bin_links.append((link_path, raw_dest))
                for target, data, mode in (pending_other if use_atomic else pending):
                    if target == tickets:
                        if _seed_if_missing(target, data, mode, backups):
                            written.append(str(target))
                    else:
                        write(target, data, mode, backups, home)
                        written.append(str(target))
        if migrated:
            print(f"Migrated ~/.local/bin to atomic release links; re-run install to apply the new revision. Backups: {backups}")
            return
        require_v2_healthy(home)
        retire_notes, still_loaded, _ = retire_v2_legacy_jobs(home, retired, records=retired_records)
        for note in retire_notes:
            print(note)
        if still_loaded:
            raise RuntimeError("Legacy coordinator jobs still loaded: " + ", ".join(still_loaded))
        drive_notes, still_drive = stop_drive_processes(home, coordinator)
        for note in drive_notes:
            print(note)
        if still_drive:
            raise RuntimeError(f"Legacy drive.py processes still running: {still_drive}")
        job_plan = converge_jobs(
            home, holds, jobs, changed_plists,
            revive_disabled=revive_disabled, mutations=v2_mutations,
        )
        for note in reload_jobs(home, [(label, target) for label, target in changed_jobs
                                       if job_plan is None or label not in jobs]):
            print(note)
        if job_plan and job_plan["would_flag"]:
            raise RuntimeError("Disabled coordinator jobs require --revive-disabled")
        if backups is not None or read_regular(receipt_target) is None:
            receipt = {
                "harness": "v2",
                "v2_job": V2_TICK_JOB,
                "retired_jobs": list(retired),
                "checkout": str(checkout),
                "source_sha": source_sha,
                "installed_at": time.time(),
                "written": written,
                "backups": str(backups) if backups is not None else None,
            }
            if backups is not None:
                write(receipt_target, json.dumps(receipt).encode(), 0o600, backups)
            else:
                atomic_write(receipt_target, json.dumps(receipt).encode(), 0o600)
    except (OSError, ValueError, RuntimeError) as exc:
        rb_errors = _rollback_v2_handoff(
            home,
            backups,
            retired_records,
            v2_jobs_mutations=v2_mutations,
            v2_plists=jobs,
            bin_state=bin_state,
            removed_bin_links=removed_bin_links,
        )
        if rb_errors:
            raise RuntimeError(f"{exc}; rollback incomplete: {'; '.join(rb_errors)}") from exc
        raise RuntimeError(f"{exc}; replaced files rolled back") from exc
    if bin_state is not None:
        with contextlib.suppress(FileNotFoundError), safe_parent(home / BIN_RELEASES / ".migrated-at") as p:
            os.unlink(".migrated-at", dir_fd=p)
    if backups is not None:
        print(f"Wrote {len(written)} v2 coordinator files. Backups: {backups}")
    else:
        print("Wrote 0 v2 coordinator files. Already in sync and healthy.")


def verify_v2(
    checkout: Path,
    home: Path | None = None,
    *,
    coordinator: Path | None = None,
    main_ref: str = "refs/remotes/origin/main",
    fetch: bool = True,
    interval: int = V2_TICK_INTERVAL,
) -> dict:
    """Verify Harness v2 files against origin/main and confirm only dev.coordinator.v2.tick runs."""
    home = home or Path.home()
    coordinator = coordinator or coordinator_dir(home)

    def git(*args: str) -> str:
        return subprocess.check_output(
            ["git", "-C", str(checkout), *args], stderr=subprocess.PIPE, text=True, timeout=60,
        ).strip()

    def launchctl(*args: str) -> str:
        try:
            return subprocess.run(["launchctl", *args], check=True, capture_output=True, text=True, timeout=15).stdout
        except subprocess.CalledProcessError as exc:
            detail = (exc.stderr or exc.stdout or str(exc)).strip()
        except (OSError, subprocess.TimeoutExpired) as exc:
            detail = str(exc)
        raise RuntimeError(f"launchctl {' '.join(args)}: {detail}")

    try:
        if fetch:
            git("fetch", "-q", "origin", "+refs/heads/main:refs/remotes/origin/main")
        main_sha = git("rev-parse", "--verify", "--end-of-options", f"{main_ref}^{{commit}}")
        checkout_sha = git("rev-parse", "HEAD")
        with tempfile.TemporaryDirectory(prefix="mac-ops-verify-v2-") as directory:
            snapshot = Path(directory)
            archive = snapshot / "main.tar"
            archive_paths = ["coordinator"]
            for extra_path in (WORKTREE_SCAN_DIR, M1_HEALTH_SCRIPT):
                if git("ls-tree", "-r", "--name-only", main_sha, "--", extra_path):
                    archive_paths.append(extra_path)
            git("archive", "--format=tar", "--output", str(archive), main_sha, "--", *archive_paths)
            subprocess.run(["tar", "-xf", str(archive), "-C", directory], capture_output=True, check=True, timeout=60)
            snap_bin = snapshot / "coordinator/core-ts/dist/coord"
            if not snap_bin.is_file() and (checkout / "coordinator/core-ts/dist/coord").is_file():
                snap_bin.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(checkout / "coordinator/core-ts/dist/coord", snap_bin)
            wanted_v2: list[tuple[Path, bytes, int]] = []
            pending = v2_changes(snapshot, home, interval=interval, out_wanted=wanted_v2)
            retired_links = retired_bin_links(home, {t for t, _, _ in wanted_v2 if bin_link_target(t, home) is not None})
            retired = v2_retired_jobs(snapshot, home)
    except subprocess.SubprocessError as exc:
        raise RuntimeError("Cannot render v2 installer files from origin/main") from exc

    differ = sorted([str(t) for t, _, _ in pending] + [str(p) for p in retired_links])
    retired_set = set(retired)
    labels = sorted(retired_set | set(V2_JOBS))
    loaded_jobs = disabled_jobs = held_jobs = None
    jobs_error = None
    try:
        holds = _load_job_holds(home)
        held_jobs = holds.keys()
        require_real_home()
        listing = [line.split(maxsplit=2) for line in launchctl("list").splitlines() if line.strip()]
        if listing[:1] != [["PID", "Status", "Label"]] or any(len(row) != 3 for row in listing):
            raise ValueError("launchctl list: invalid output")
        loaded_jobs = {row[2] for row in listing[1:]}
        rows = launchctl("print-disabled", f"gui/{os.getuid()}").strip().splitlines()
        entries = [re.fullmatch(r'\s*"([^"]+)"\s*=>\s*(enabled|disabled|true|false)', row) for row in rows[1:-1]]
        if rows[:1] != ["disabled services = {"] or rows[-1].strip() != "}" or None in entries:
            raise ValueError("launchctl print-disabled: invalid output")
        disabled_jobs = {entry[1] for entry in entries if entry and entry[2] in ("disabled", "true")}
    except (OSError, RuntimeError, ValueError) as exc:
        jobs_error = str(exc)

    jobs = {
        label: {
            "loaded": label in loaded_jobs if loaded_jobs is not None else None,
            "disabled": label in disabled_jobs if disabled_jobs is not None else None,
            "held": label in held_jobs if held_jobs is not None else None,
            "retired": label in retired_set,
        }
        for label in labels
    }
    leftover_plists = sorted(str(p) for label in retired if (p := retired_plist(label, home)).is_file())
    bad_labels = [
        label for label, job in jobs.items()
        if jobs_error is not None
        or (job["loaded"] if job["retired"] else (not job["loaded"] or job["disabled"] or job["held"]))
    ]
    running_drive = drive_pids(home, coordinator) if is_real_home(home) else []
    jobs_ok = jobs_error is None and not bad_labels and not leftover_plists and not running_drive
    files_match = not differ
    matched = files_match and checkout_sha == main_sha and jobs_ok
    target = home / ".local/state/mac-ops" / RECEIPT_NAME
    saved = read_regular(target)
    receipt = json.loads(saved[0]) if saved is not None else {}
    installed = main_sha if files_match else receipt.get("verified_sha") or receipt.get("source_sha")
    if matched and saved is not None and receipt.get("verified_sha") != main_sha:
        atomic_write(target, json.dumps({**receipt, "verified_sha": main_sha, "verified_at": time.time()}).encode(), 0o600)
    return {
        "harness": "v2",
        "main_sha": main_sha,
        "checkout_sha": checkout_sha,
        "installed_sha": installed,
        "match": matched,
        "v2_job": V2_TICK_JOB,
        "jobs": jobs,
        "jobs_ok": jobs_ok,
        "jobs_bad": {"count": len(bad_labels), "labels": bad_labels},
        "jobs_error": jobs_error,
        "retired_plists": leftover_plists,
        "retired_bin_links": [str(p) for p in retired_links],
        "drive_pids": running_drive,
        "differ": differ,
    }


def status_v2(
    checkout: Path,
    home: Path | None = None,
    *,
    coordinator: Path | None = None,
    smoke: bool = True,
    interval: int = V2_TICK_INTERVAL,
) -> None:
    home = home or Path.home()
    coordinator = coordinator or coordinator_dir(home)
    wanted_v2: list[tuple[Path, bytes, int]] = []
    pending = v2_changes(checkout, home, interval=interval, out_wanted=wanted_v2)
    retired_links = retired_bin_links(home, {t for t, _, _ in wanted_v2 if bin_link_target(t, home) is not None})
    retired = v2_retired_jobs(checkout, home)
    leftovers = [str(p) for label in retired if (p := retired_plist(label, home)).is_file()]
    checks = v2_smoke_checks(home) if smoke else []
    print(json.dumps({
        "harness": "v2",
        "v2_job": V2_TICK_JOB,
        "in_sync": not pending and not leftovers and not retired_links,
        "healthy": all(check["healthy"] for check in checks),
        "smoke_checks": checks,
        "differs": [str(t) for t, _, _ in pending],
        "retired_bin_links": [str(p) for p in retired_links],
        "retired_jobs": list(retired),
        "retired_leftovers": leftovers,
        "drive_pids": drive_pids(home, coordinator),
    }, indent=2))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "action", choices=("install", "status", "verify"), nargs="?", default="install"
    )
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument(
        "--v2", action="store_true",
        default=True,
        help="Install, inspect, or verify Harness v2 (default; loads only dev.coordinator.v2.tick and retires old jobs)",
    )
    parser.add_argument("--revive-disabled", metavar="LABEL", help="Enable one disabled coordinator job during install")
    parser.add_argument("--no-smoke", action="store_true", help="status only: skip the smoke checks")
    parser.add_argument(
        "--overwrite-local-mods",
        action="store_true",
        help="Overwrite Herdr mod files edited locally since the last install",
    )
    parser.add_argument(
        "--coordinator-dir",
        help="Coordinator runtime folder that holds the overnight layout",
    )
    args = parser.parse_args()
    if args.revive_disabled is not None and args.action != "install":
        parser.error("--revive-disabled requires install")
    if args.dry_run and args.action != "install":
        parser.error("--dry-run requires install")
    checkout = Path(__file__).resolve().parent
    coordinator = coordinator_dir(Path.home(), args.coordinator_dir)
    if args.action == "status":
        if args.v2:
            status_v2(checkout, coordinator=coordinator, smoke=not args.no_smoke)
        else:
            status(checkout, coordinator, not args.no_smoke)
        return
    if args.action == "verify":
        result = verify_v2(checkout, coordinator=coordinator) if args.v2 else verify(checkout, coordinator=coordinator)
        print(json.dumps(result, indent=2))
        sys.exit(0 if result["match"] else 1)
    if not args.dry_run and sys.platform != "darwin":
        raise RuntimeError("Coordinator install requires macOS")
    if args.v2:
        install_v2(checkout, args.dry_run, coordinator=coordinator, revive_disabled=args.revive_disabled)
        return
    install(
        checkout, args.dry_run, coordinator=coordinator,
        overwrite_local_mods=args.overwrite_local_mods, revive_disabled=args.revive_disabled,
    )


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, RuntimeError) as exc:
        print("mac-ops: " + str(exc), file=sys.stderr)
        sys.exit(1)
