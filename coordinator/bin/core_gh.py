"""Typed Tier-0/1 GitHub and merge-watch core primitives."""
from __future__ import annotations

import argparse, base64, json, math, os, re, subprocess, sys, time
from collections.abc import Callable, Iterable, Mapping, Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

if TYPE_CHECKING:
    import core_store, gh_gateway, journal
    _TreeEntry = tuple[Any, Any, Any]
    _TreeListing = tuple[dict[str, _TreeEntry], dict[str, str]]
elif __package__:
    from . import core_store, journal
    sys.modules.setdefault("journal", journal)
    from . import gh_gateway
else:
    import core_store, gh_gateway, journal

REFS: re.Pattern[str] = re.compile(r"\bRefs #(\d+)")
LANE_EV: frozenset[str] = frozenset(("gate_queued", "gate_verdict", "merge_held"))
STATE: str = os.path.expanduser("~/.local/state/coordinator/merge-watch-cursors.json")
TICKETS: str = os.path.join(os.path.dirname(os.path.realpath(__file__)), "..", "config", "tickets.json")
LOOKBACK: int = 3
LIMIT: int = 300
_REQUIRED_HEALTH_TICKS: dict[str, int] = {"selftest": 1, "journal_writes": 1, "gate_runs": 2, "builder_starts": 2, "load": 2}

def watched_repos(path: str | Path = TICKETS) -> dict[str, Any]:
    try:
        with open(path, encoding="utf-8") as handle:
            loaded = json.load(handle)
        if not isinstance(loaded, dict): raise ValueError("tickets config must be a JSON object")
        raw = loaded.get("repos")
        repos: dict[str, Any] = dict(raw) if isinstance(raw, Mapping) else {}
    except (OSError, ValueError) as exc:
        print(f"merge_watch: tickets unreadable: {exc}", file=sys.stderr); repos = {}
    repos.setdefault("shyamsivakumar/sams-llm-wiki", {})
    return repos

def gh_merged(repo: str, since_day: str, fields: str = "number,headRefOid,body,mergedAt,mergedBy",
              run: Callable[..., Any] = subprocess.run) -> list[dict[str, Any]]:
    cmd = ["gh", "pr", "list", "-R", repo, "--state", "merged", "--search", f"merged:>={since_day}", "--limit", str(LIMIT), "--json", fields]
    try: result = run(cmd, capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired) as exc: raise RuntimeError(str(exc)) from exc
    if result.returncode: raise RuntimeError((result.stderr or result.stdout or "gh failed").strip())
    try: rows = json.loads(result.stdout or "[]")
    except ValueError as exc: raise RuntimeError(f"bad json: {exc}") from exc
    if not isinstance(rows, list): raise RuntimeError("gh pr list did not return a list")
    return cast(list[dict[str, Any]], rows)

def classify_path(prior: Sequence[Mapping[str, Any]], merged_by: Any, cfg: Mapping[str, Any] | None) -> str:
    events, actors = {row.get("event") for row in prior}, {row.get("actor") for row in prior}
    if events & LANE_EV and "lane" in actors: return "lane"
    if (cfg or {}).get("builtBy") == "harness" or "harness" in actors: return "harness"
    if isinstance(merged_by, Mapping) and merged_by.get("login") and not merged_by.get("is_bot"): return "human"
    return "outside"

def emit_merged_once(repo: str, number: int, head: str, ticket: int | None, fields: Mapping[str, Any],
                     now: float | None = None) -> dict[str, Any] | None:
    del now
    row = cast(Any, journal).emit("merged", "merge_watch", repo=repo, pr=number, head=head, ticket=ticket, **fields)
    return row if isinstance(row, dict) else None

def run_watch(
    state_path: str | Path = STATE, lookback_days: float = LOOKBACK, dry_run: bool = False,
    now: float | None = None, run: Callable[..., Any] = subprocess.run, repos: Mapping[str, Any] | None = None,
    *, emit: Callable[[str, int, str, int | None, Mapping[str, Any]], dict[str, Any] | None] | None = None,
    fetch_merged: Callable[..., list[dict[str, Any]]] | None = None, load_repos: Callable[[], Mapping[str, Any]] | None = None,
) -> int:
    now_ts = time.time() if now is None else now
    floor = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now_ts - lookback_days * 86400))
    try:
        with open(state_path, encoding="utf-8") as handle: loaded = json.load(handle)
        state: dict[str, Any] = loaded if isinstance(loaded, dict) else {}
    except Exception as exc:
        if not isinstance(exc, FileNotFoundError): print(f"merge_watch: state unreadable: {exc}", file=sys.stderr)
        state = {}
    emit_fn, fetch_fn = (emit_merged_once if emit is None else emit), (gh_merged if fetch_merged is None else fetch_merged)
    cfg = repos if repos is not None else (watched_repos if load_repos is None else load_repos)()
    by_pr: dict[tuple[str, Any], list[dict[str, Any]]] = {}
    by_head: dict[tuple[str, Any], dict[str, Any]] = {}
    total, advanced = 0, dict(state)
    for row in cast(Any, journal).recent_rows(now_ts):
        if isinstance(row, dict) and isinstance(row.get("repo"), str):
            rname, pr_num = row["repo"], row.get("pr")
            if pr_num is not None: by_pr.setdefault((rname, int(pr_num) if str(pr_num).isdigit() else pr_num), []).append(row)
            if row.get("event") == "gate_verdict" and row.get("head"): by_head[(rname, row["head"])] = row
    for repo, repo_cfg in sorted(cfg.items()):
        cursor = state.get(repo)
        try: merged = fetch_fn(repo, (cursor if isinstance(cursor, str) and cursor else floor)[:10], run=run)
        except RuntimeError as exc: print(f"merge_watch: skip {repo}: {exc}", file=sys.stderr); continue
        truncated, written, newest, hold = len(merged) >= LIMIT, 0, cursor if isinstance(cursor, str) else None, False
        if truncated: print(f"merge_watch: {repo}: truncated at {LIMIT}, cursor held", file=sys.stderr)
        for pr in merged:
            at, number, head = str(pr.get("mergedAt") or ""), pr.get("number"), pr.get("headRefOid")
            if number is None or not head or (not cursor and at and at < floor): continue
            pr_int = int(number)
            prior = by_pr.setdefault((repo, pr_int), [])
            if any(r.get("event") == "merged" for r in prior): newest = max(newest or "", at); continue
            found, vdata = REFS.search(pr.get("body") or ""), (by_head.get((repo, head)) or {}).get("data")
            data = vdata if isinstance(vdata, dict) else {}
            fields: dict[str, Any] = {"path": classify_path(prior, pr.get("mergedBy"), repo_cfg), "merged_at": at or None,
                                      **({"verdict": data["verdict"]} if "verdict" in data else {})}
            emitted: Any = True if dry_run else emit_fn(repo, pr_int, str(head), int(found.group(1)) if found else None, fields)
            if emitted is None and not dry_run and not any(
                isinstance(r, dict) and r.get("event") == "merged" and r.get("repo") == repo and r.get("pr") == pr_int
                for r in cast(Any, journal).recent_rows(now_ts)
            ): hold = True; continue
            written += 1; newest = max(newest or "", at)
            if not dry_run: prior.append({"event": "merged", "actor": "merge_watch", "repo": repo, "pr": pr_int})
        if newest and not truncated and not hold: advanced[repo] = newest
        total += written; print(f"merge_watch: {repo}: wrote {written}, cursor {advanced.get(repo) or cursor or floor}")
    if not dry_run: core_store.atomic_write_text(state_path, json.dumps(advanced, sort_keys=True, indent=2) + "\n")
    return total

def post_merge_watch(rows: Iterable[Any], merge: Any) -> list[dict[str, Any]]:
    if not isinstance(merge, Mapping) or type(merge.get("ts")) not in (int, float): return []
    merge_ts: float = merge["ts"]
    ticks: dict[float, Mapping[str, Any]] = {
        r["ts"]: r for r in rows if isinstance(r, Mapping) and r.get("event") == "merge_health_tick"
        and type(r.get("ts")) in (int, float) and 0 <= r["ts"] < float("inf")}
    before_ts = max((ts for ts in ticks if ts < merge_ts), default=None)
    before = ticks.get(before_ts, {}) if before_ts is not None else {}
    before_data = before.get("data")
    if not merge.get("sha") or not merge.get("parent") or before.get("head") != merge["parent"] or not isinstance(before_data, Mapping):
        return []
    after = [cast(Mapping[str, Any], ticks[ts]["data"]) for ts in sorted(ts for ts in ticks if ts >= merge_ts)[:2]
             if ticks[ts].get("head") == merge["sha"] and isinstance(ticks[ts].get("data"), Mapping)]
    return [{"merge": merge["sha"], "signal": signal, "before": True, "after": False}
            for signal, required in _REQUIRED_HEALTH_TICKS.items()
            if before_data.get(signal) is True and sum(tick.get(signal) is False for tick in after) >= required]

def revert_merge(repo: str, sha: str, *, signal: str | None = None, before: Any = None, after: Any = None,
                 observed_head: str | None = None) -> bool:
    return bool(cast(Any, gh_gateway).revert_merge(repo, sha, signal=signal, before=before, after=after, observed_head=observed_head))

def merge_watch_main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", default=os.environ.get("COORD_MERGE_WATCH_STATE", STATE))
    parser.add_argument("--lookback-days", type=float, default=LOOKBACK)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    print(f"merge_watch: wrote {run_watch(state_path=args.state, lookback_days=args.lookback_days, dry_run=args.dry_run)} merged row(s)")
    return 0


PROOF_NAME: str = "check-proof.md"
DEFAULT_PROOF: str = f"evidence/{PROOF_NAME}"
FOUND: str = "found"
MISSING: str = "missing"
UNREADABLE: str = "unreadable"


def proof_path_for(key: str | None, issue: int | str | None) -> str:
    if not key or issue is None:
        return DEFAULT_PROOF
    return f"evidence/{key}-{issue}/{PROOF_NAME}"


def fetch_proof(
    repo: str,
    path: str | None,
    head: str,
    *,
    run: Callable[..., Any] | None = None,
) -> tuple[str, str | None]:
    if not path:
        return MISSING, None
    runner = cast(Any, gh_gateway).run if run is None else run
    try:
        result = runner(["gh", "api", f"repos/{repo}/contents/{path}?ref={head}"], timeout=60)
    except subprocess.TimeoutExpired:
        return UNREADABLE, "the read timed out"
    except OSError as exc:
        return UNREADABLE, str(exc)
    if result.returncode:
        stderr = str(result.stderr or "")
        if "404" in stderr or "Not Found" in stderr:
            return MISSING, None
        return UNREADABLE, stderr.strip().splitlines()[0] if stderr.strip() else "GitHub returned an error"
    try:
        blob = json.loads(result.stdout)
    except (ValueError, TypeError):
        return UNREADABLE, "GitHub returned no JSON"
    if not isinstance(blob, Mapping) or "content" not in blob:
        return UNREADABLE, "GitHub returned no content for the file"
    if blob.get("encoding") not in (None, "base64"):
        return UNREADABLE, "GitHub returned a file this reader cannot decode"
    try:
        raw = blob["content"]
        if not isinstance(raw, (str, bytes)):
            raise ValueError("non-string content")
        text = base64.b64decode(raw).decode("utf-8", "replace")
    except (ValueError, UnicodeDecodeError):
        return UNREADABLE, "GitHub returned a file this reader cannot decode"
    if not text.strip():
        return UNREADABLE, "the file is empty"
    return FOUND, text


def proof_section(state: str, text: str | None, path: str) -> str:
    if state == FOUND:
        return (f"Proof file `{path}` at this head:\n\n```\n{(text or '').strip()}\n```\n\n"
                "Read it before the diff. Every check it lists must be `passed`; a `failed` or "
                "`not run` check is a finding. It names the commit it checked: confirm that "
                "commit is this head or an ancestor of it, and that the diff between them only "
                "adds the proof file.")
    if state == UNREADABLE:
        return (f"Proof file `{path}` could not be read ({text}). That is a failed read, not a "
                "confirmed absence: say so in one line, and treat the checks as unproven.")
    return (f"Proof file: this pull request carries none at `{path}`. Say so in one line; "
            "a missing proof file alone does not block.")


PROMPT_FILE_NAMES: tuple[str, ...] = (
    "agent-rules.md", "answer_format.py", "gate_bar.py", "gate_policy.py",
    "lane_briefs.py", "playbook.md", "code-reviewer.md", "skill.md",
)
PROMPT_DIRS: tuple[str, ...] = ("skills", "prompts")
HOLD: str = "hold"
CLEAR: str = "clear"
UNKNOWN: str = "unknown"
LOOP_HOLD: str = "loop_hold"
DEFAULT_BASE: str = "main"
TREE_REQUESTS: int = 5000


def is_prompt_path(path: Any) -> bool:
    parts = [part.lower() for part in str(path or "").split("/") if part]
    if not parts:
        return False
    return parts[-1] in PROMPT_FILE_NAMES or any(part in PROMPT_DIRS for part in parts[:-1])


def is_loop_path(path: Any) -> bool:
    parts = [part.lower() for part in str(path or "").split("/") if part]
    if not parts:
        return False
    return parts[0] == "coordinator" or parts[-1].startswith("heavy") or parts[-1] == "install_coordinator.py"


def scan_diff(
    fetch: Callable[[str], Any],
    repo: str,
    base: str,
    head: str,
    attempts: int = 2,
    *,
    diff_fn: Callable[[Callable[[str], Any], str, str, str], Iterable[Any] | None] | None = None,
) -> str:
    differ = _tree_diff if diff_fn is None else diff_fn
    if differ is None:
        return UNKNOWN
    for _ in range(max(1, attempts)):
        try:
            paths = differ(fetch, repo, base, head)
        except (RuntimeError, ValueError, subprocess.SubprocessError):
            continue
        if paths is not None:
            return prompt_scan(paths)
    return UNKNOWN


def entry_paths(entry: Any) -> list[str]:
    if not isinstance(entry, dict):
        return []
    return [cast(str, path) for path in (entry.get("filename"), entry.get("previous_filename")) if path]


def entries_paths(entries: Iterable[Any] | None) -> list[str]:
    return [path for entry in entries or () for path in entry_paths(entry)]


def page_entries(pages: Any) -> list[dict[str, Any]] | None:
    if not isinstance(pages, list) or not all(isinstance(page, list) for page in pages):
        return None
    return [cast(dict[str, Any], entry) for page in pages for entry in page if isinstance(entry, dict)]


def prompt_change(paths: Iterable[Any] | None) -> bool:
    if paths is None:
        raise ValueError("a path list GitHub could not give is unknown, not clear; use prompt_scan")
    return any(is_prompt_path(path) for path in paths)


def list_is_complete(entries: Iterable[Any] | None, changed_files: Any) -> bool:
    if not isinstance(changed_files, int):
        return False
    items = list(entries or ())
    if len(items) < changed_files:
        return False
    return all(isinstance(e, dict) and isinstance(e.get("filename"), str) and bool(e["filename"]) for e in items)


def prompt_scan(paths: Iterable[Any] | None) -> str:
    if paths is None:
        return UNKNOWN
    if any(is_loop_path(path) and not is_prompt_path(path) for path in paths):
        return LOOP_HOLD
    return HOLD if prompt_change(paths) else CLEAR


def one_object(value: Any) -> dict[str, Any] | None:
    if isinstance(value, dict):
        return cast(dict[str, Any], value)
    if isinstance(value, list):
        for row in value:
            if isinstance(row, dict):
                return cast(dict[str, Any], row)
    return None


def tree_entries(tree: Any, prefix: str = "") -> dict[str, _TreeEntry] | None:
    obj = one_object(tree)
    if not isinstance(obj, dict) or obj.get("truncated"): return None
    entries = obj.get("tree")
    if not isinstance(entries, list): return None
    paths: dict[str, _TreeEntry] = {}
    for entry in entries:
        if not isinstance(entry, dict) or entry.get("type") == "tree": continue
        path = entry.get("path")
        if not isinstance(path, str) or not path: return None
        paths[prefix + path] = (entry.get("type"), entry.get("mode"), entry.get("sha"))
    return paths

def tree_paths(fetch: Callable[[str], Any], repo: str, ref: str, requests: list[int] | None = None) -> dict[str, _TreeEntry] | None:
    budget = [TREE_REQUESTS] if requests is None else requests
    budget[0] -= 1
    if budget[0] < 0: return None
    root = fetch(f"repos/{repo}/git/trees/{ref}?recursive=1")
    complete = tree_entries(root)
    if complete is not None: return complete
    tree = one_object(root)
    if not isinstance(tree, dict) or not tree.get("truncated"): return None
    paths: dict[str, _TreeEntry] = {}
    stack: list[tuple[Any, str]] = [(ref, "")]
    while stack:
        sha, prefix = stack.pop()
        if not isinstance(sha, str) or not sha: return None
        budget[0] -= 1
        if budget[0] < 0: return None
        directory = one_object(fetch(f"repos/{repo}/git/trees/{sha}"))
        if not isinstance(directory, dict) or directory.get("truncated"): return None
        entries = directory.get("tree")
        if not isinstance(entries, list): return None
        for entry in entries:
            if not isinstance(entry, dict): return None
            path = entry.get("path")
            if not isinstance(path, str) or not path: return None
            if entry.get("type") == "tree":
                sub_sha = entry.get("sha")
                if not isinstance(sub_sha, str) or not sub_sha: return None
                stack.append((sub_sha, f"{prefix}{path}/")); continue
            paths[prefix + path] = (entry.get("type"), entry.get("mode"), entry.get("sha"))
    return paths

def parse_listing(listing: Any) -> _TreeListing | None:
    obj = one_object(listing)
    if not isinstance(obj, dict) or obj.get("truncated"): return None
    entries = obj.get("tree")
    if not isinstance(entries, list): return None
    files: dict[str, _TreeEntry] = {}
    directories: dict[str, str] = {}
    for entry in entries:
        if not isinstance(entry, dict): return None
        path = entry.get("path")
        if not isinstance(path, str) or not path: return None
        if entry.get("type") == "tree":
            sha = entry.get("sha")
            if not isinstance(sha, str) or not sha: return None
            directories[path] = sha; continue
        files[path] = (entry.get("type"), entry.get("mode"), entry.get("sha"))
    return files, directories

def read_listing(fetch: Callable[[str], Any], repo: str, ref: str, budget: list[int], recursive: bool = False) -> _TreeListing | None:
    budget[0] -= 1
    if budget[0] < 0: return None
    return parse_listing(fetch(f"repos/{repo}/git/trees/{ref}{'?recursive=1' if recursive else ''}"))

def walked_changes(
    fetch: Callable[[str], Any], repo: str, before: _TreeListing | None, base: str,
    after: _TreeListing | None, head: str, budget: list[int],
) -> list[str] | None:
    def root(side: _TreeListing | None, ref: str) -> _TreeListing | None:
        if side is None: return read_listing(fetch, repo, ref, budget)
        files, directories = side
        return ({p: e for p, e in files.items() if "/" not in p}, {p: s for p, s in directories.items() if "/" not in p})

    before_root, after_root = root(before, base), root(after, head)
    if before_root is None or after_root is None: return None
    changed: set[str] = set()
    stack: list[tuple[_TreeListing, _TreeListing, str]] = [(before_root, after_root, "")]
    while stack:
        (before_files, before_dirs), (after_files, after_dirs), prefix = stack.pop()
        for name, entry in after_files.items():
            if before_files.get(name) != entry: changed.add(prefix + name)
        for name in before_files:
            if name not in after_files: changed.add(prefix + name)
        for name in set(before_dirs) | set(after_dirs):
            before_sha, after_sha = before_dirs.get(name), after_dirs.get(name)
            if before_sha is not None and before_sha == after_sha: continue
            sides: list[_TreeListing] = []
            for sha in (before_sha, after_sha):
                side: _TreeListing | None = ({}, {}) if sha is None else read_listing(fetch, repo, sha, budget)
                if side is None: return None
                sides.append(side)
            stack.append((sides[0], sides[1], f"{prefix}{name}/"))
    return sorted(changed)

def changed_paths(before: Any, after: Any) -> list[str] | None:
    if not isinstance(before, dict) or not isinstance(after, dict): return None
    changed: set[str] = {path for path, sha in after.items() if before.get(path) != sha}
    changed.update(path for path in before if path not in after)
    return sorted(changed)

def tree_diff(fetch: Callable[[str], Any], repo: str, base: str, head: str, requests: list[int] | None = None) -> list[str] | None:
    budget = [TREE_REQUESTS] if requests is None else requests
    compare = one_object(fetch(f"repos/{repo}/compare/{base}...{head}"))
    merge_base = ((compare or {}).get("merge_base_commit") or {}).get("sha")
    if not isinstance(merge_base, str) or not merge_base: return None
    before = read_listing(fetch, repo, merge_base, budget, recursive=True)
    after = read_listing(fetch, repo, head, budget, recursive=True)
    if before is not None and after is not None: return changed_paths(before[0], after[0])
    return walked_changes(fetch, repo, before, merge_base, after, head, budget)

_tree_diff: Callable[[Callable[[str], Any], str, str, str], Iterable[Any] | None] | None = tree_diff

AUTO_RELEASE_REPO, AUTO_RELEASE_PROJECT, AUTO_RELEASE_SERVICE, AUTO_RELEASE_ENV_ID = "shyamsivakumar/alpha-agent", "b00a19ea-e989-4c5b-a385-fa3e6daf0b95", "d609e19a-70bb-4ce9-8d0e-a0fe876d16ab", "cbdf2e73-bb69-460e-aac6-554f67c02657"
AUTO_RELEASE_BATCH_WINDOW, AUTO_RELEASE_MAX_PREFLIGHT_RETRIES, AUTO_RELEASE_SHA_RE = 600, 3, re.compile(r"^[0-9a-f]{40}$")
AUTO_RELEASE_TERMINAL_STATUSES = ("passed", "rolled_back", "rollback_failed", "gate_failed", "superseded")
AUTO_RELEASE_RW_STATUS_CMD = ("railway", "deployment", "list", "--project", AUTO_RELEASE_PROJECT, "--environment", AUTO_RELEASE_ENV_ID, "--service", AUTO_RELEASE_SERVICE, "--limit", "20", "--json")
AUTO_RELEASE_TERMINAL_DEPLOY_STATES, AUTO_RELEASE_IDLE_DEPLOY_STATES = frozenset(("success", "failed", "crashed", "removed", "skipped")), frozenset(("idle", "none", "success", "failed", "crashed", "removed", "skipped"))
def auto_release_sha(v: Any) -> str:
    if isinstance(v, str) and AUTO_RELEASE_SHA_RE.fullmatch(v): return v
    raise ValueError(f"invalid sha: {v!r}")
def auto_release_ts(v: Any) -> float:
    if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v): return float(v)
    if isinstance(v, str) and v.strip():
        dt = datetime.fromisoformat(v.strip().replace("Z", "+00:00"))
        return (dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt).timestamp()
    raise ValueError(f"invalid timestamp: {v!r}")
def auto_release_check_cmd(argv: Any) -> list[str]:
    raw = list(argv) if isinstance(argv, (list, tuple)) else []
    if not raw or not all(isinstance(a, str) and a for a in raw): raise ValueError("invalid command argv")
    cmd = cast(list[str], raw)
    if cmd[0] == "railway" and cmd != list(AUTO_RELEASE_RW_STATUS_CMD) and (len(cmd) != 11 or cmd[:3] != ["railway", "redeploy", "--commit"] or cmd[4:] != ["--project", AUTO_RELEASE_PROJECT, "--environment", AUTO_RELEASE_ENV_ID, "--service", AUTO_RELEASE_SERVICE, "--yes"] or not AUTO_RELEASE_SHA_RE.fullmatch(cmd[3])): raise ValueError(f"forbidden railway command: {cmd!r}")
    return cmd
def auto_release_plan(merges: Any, window: int | float = AUTO_RELEASE_BATCH_WINDOW) -> list[dict[str, Any]]:
    if isinstance(merges, (str, bytes, dict)) or isinstance(window, bool) or not isinstance(window, (int, float)) or not math.isfinite(window) or window < 0: raise ValueError("invalid merges or window")
    items: list[tuple[float, int, int, dict[str, Any]]] = []; batches: list[dict[str, Any]] = []
    for i, raw in enumerate(merges):
        if not isinstance(raw, dict): raise ValueError("merge entry must be a dict")
        if raw.get("repo", AUTO_RELEASE_REPO) != AUTO_RELEASE_REPO or raw.get("branch", "main") != "main": continue
        pr, ts = raw.get("pr"), auto_release_ts(raw.get("merged_at"))
        if pr is not None and (isinstance(pr, bool) or not isinstance(pr, int) or pr <= 0): raise ValueError(f"invalid pr: {pr!r}")
        entry: dict[str, Any] = {"repo": AUTO_RELEASE_REPO, "branch": "main", "head": auto_release_sha(raw.get("head")), "merged_at": ts, **({"pr": pr} if pr is not None else {}), **({"miss_at": auto_release_ts(raw["miss_at"])} if raw.get("miss_at") is not None else {})}
        items.append((ts, pr if isinstance(pr, int) else 0, i, entry))
    for _, _, _, e in sorted(items, key=lambda r: r[:3]):
        if not batches or e["merged_at"] - batches[-1]["started_at"] > window: batches.append({"repo": AUTO_RELEASE_REPO, "head": e["head"], "merges": [e], "started_at": e["merged_at"], "ended_at": e["merged_at"]})
        else: batches[-1]["merges"].append(e); batches[-1]["head"], batches[-1]["ended_at"] = e["head"], e["merged_at"]
    for b in batches:
        misses: list[float] = [m["miss_at"] for m in b["merges"] if "miss_at" in m]
        b["prs"], b["miss_at"] = [m["pr"] for m in b["merges"] if "pr" in m], (min(misses) if misses else None)
        b["miss_to_fix_s"] = round(max(0.0, b["ended_at"] - b["miss_at"]), 3) if b["miss_at"] is not None else None
    return batches
def auto_release_daily_metric(runs: Iterable[Any], day: str | None = None) -> dict[str, Any]:
    vals: list[float] = sorted(r["miss_to_fix_s"] / 60.0 for r in runs if isinstance(r, dict) and r.get("status") == "passed" and isinstance(r.get("miss_to_fix_s"), (int, float)) and r["miss_to_fix_s"] >= 0 and (day is None or (isinstance(r.get("released_at"), (int, float)) and time.strftime("%Y-%m-%d", time.gmtime(r["released_at"])) == day)))
    if not vals: return {"count": 0, "median_m": None, "mean_m": None, "max_m": None}
    m = len(vals) // 2; return {"count": len(vals), "median_m": round(vals[m] if len(vals) % 2 else (vals[m - 1] + vals[m]) / 2.0, 1), "mean_m": round(sum(vals) / len(vals), 1), "max_m": round(vals[-1], 1)}
def auto_release_fmt(res: Mapping[str, Any]) -> tuple[Iterable[Any], str, str]:
    return (res.get("prs") or (), f"{res['miss_to_fix_s'] / 60.0:.1f}m" if isinstance(res.get("miss_to_fix_s"), (int, float)) else "-", "ok" if res.get("rolled_back") else ("failed" if res.get("status") == "rollback_failed" else "none"))
def auto_release_format_dm(res: Mapping[str, Any]) -> str:
    prs, mtf, rb = auto_release_fmt(res); return " ".join(f"alpha-agent auto-release {str(res['status']).upper()} head={res['head'][:8]} prs={','.join(f'#{p}' for p in prs) or '-'} failed={res.get('failed_stage') or 'none'} rollback={rb} miss_to_fix={mtf}".splitlines())
def auto_release_format_issue_table(res: Mapping[str, Any]) -> str:
    prs, mtf, rb = auto_release_fmt(res); return f"| Head | PRs | Status | Failed stage | Rollback | Miss-to-fix |\n| --- | --- | --- | --- | --- | --- |\n| `{res['head'][:8]}` | {', '.join(f'#{p}' for p in prs) or '-'} | {res['status']} | {res.get('failed_stage') or '-'} | {rb} | {mtf} |"
def auto_release_deploy_is_idle(st: Any) -> bool:
    if isinstance(st, bool): return not st
    if isinstance(st, str): return st.strip().lower() in AUTO_RELEASE_IDLE_DEPLOY_STATES
    if isinstance(st, list): return bool(st) and all(isinstance(d, dict) and isinstance(d.get("status"), str) and d["status"].strip().lower() in AUTO_RELEASE_TERMINAL_DEPLOY_STATES for d in st)
    return isinstance(st, dict) and not (("active" in st and st["active"] is not False) or ("status" in st and (not isinstance(st["status"], str) or st["status"].strip().lower() not in AUTO_RELEASE_IDLE_DEPLOY_STATES))) and (auto_release_deploy_is_idle(st["deployments"]) if "deployments" in st else (("status" in st) or (st.get("active") is False)))
def auto_release_unrecovered(jrows: Iterable[Mapping[str, Any]]) -> tuple[dict[str, Any], set[str], set[str], set[str], set[str], set[str], set[str], dict[str, dict[str, Any]]]:
    open_heads: dict[str, Any] = {}; dm_done: set[str] = set(); issue_done: set[str] = set(); verified: set[str] = set()
    rb_failed: set[str] = set(); rep_dm: set[str] = set(); rep_issue: set[str] = set(); pending_reports: dict[str, dict[str, Any]] = {}
    for r in jrows:
        raw_d = r.get("data"); ev, d, h = r.get("event"), cast(Mapping[str, Any], raw_d if isinstance(raw_d, dict) else r), str(r["head"])
        if ev == "auto_release_started":
            open_heads[h] = d.get("previous_sha"); dm_done.clear(); issue_done.clear()
            for s in (verified, rb_failed, rep_dm, rep_issue): s.discard(h)
        elif ev == "auto_release_verified" and h in open_heads and h not in rb_failed: verified.add(h)
        elif ev == "auto_release_rollback_started" or (ev == "auto_release" and d.get("status") == "rollback_failed"): open_heads.setdefault(h, d.get("previous_sha")); verified.discard(h); rb_failed.add(h)
        elif ev == "auto_release_reported":
            dm_ok, issue_ok, raw_rid = (d.get("dm_sent") is True), (d.get("issue_sent") is True), d.get("report_id")
            if dm_ok: rep_dm.add(h)
            if issue_ok: rep_issue.add(h)
            targets = [raw_rid] if (isinstance(raw_rid, str) and raw_rid in pending_reports) else ([k for k, v in pending_reports.items() if v.get("head", k) == h] if not isinstance(raw_rid, str) else [])
            for k in targets:
                if dm_ok: pending_reports[k]["dm_sent"] = True
                if issue_ok: pending_reports[k]["issue_sent"] = True
                if pending_reports[k]["dm_sent"] and pending_reports[k]["issue_sent"]: pending_reports.pop(k, None)
        elif (ev == "auto_release" and d.get("status") in ("passed", "rolled_back")) or ev == "auto_release_reconciled":
            open_heads.pop(h, None)
            if ev == "auto_release_reconciled" and d.get("report_pending") is True and d.get("outcome") in ("passed", "rolled_back"):
                dm_ok, issue_ok, raw_rid = (d.get("dm_sent") is True or h in rep_dm), (d.get("issue_sent") is True or h in rep_issue), d.get("report_id")
                rid: str = raw_rid if (isinstance(raw_rid, str) and raw_rid) else h
                if not (dm_ok and issue_ok): pending_reports[rid] = {"head": h, "outcome": d["outcome"], "serving_sha": d.get("serving_sha") if isinstance(d.get("serving_sha"), str) else h, "failed_stage": d.get("failed_stage") if isinstance(d.get("failed_stage"), str) else None, "dm_sent": dm_ok, "issue_sent": issue_ok}
                else: pending_reports.pop(rid, None)
            for s in (verified, rb_failed, rep_dm, rep_issue): s.discard(h)
        elif ev == "auto_release_blocked":
            if d.get("dm_sent", not d.get("dm_error")): dm_done.add(h)
            if d.get("issue_sent", not d.get("issue_error")): issue_done.add(h)
    return open_heads, dm_done, issue_done, verified, rb_failed, rep_dm, rep_issue, pending_reports
def auto_release_journal_state(all_rows: Iterable[Mapping[str, Any]], recent_rows: Iterable[Any], fallback_ts: Any = None) -> tuple[set[str], set[tuple[Any, str]], list[dict[str, Any]], str | None]:
    seen: set[str] = set(); non_main: set[tuple[Any, str]] = set(); merges: list[dict[str, Any]] = []; pre_fails: dict[str, int] = {}; last_ok: str | None = None
    for row in all_rows:
        head = row.get("head")
        if not isinstance(head, str) or not AUTO_RELEASE_SHA_RE.fullmatch(head): continue
        raw_d = row.get("data"); ev, data = row.get("event"), cast(Mapping[str, Any], raw_d if isinstance(raw_d, dict) else row)
        if ev == "auto_release":
            if data.get("status") in AUTO_RELEASE_TERMINAL_STATUSES: seen.add(head)
            if data.get("status") == "passed": last_ok = head
        elif ev == "auto_release_reconciled" and data.get("outcome") in ("passed", "rolled_back"): seen.add(head); last_ok = head if data.get("outcome") == "passed" else last_ok
    for r in recent_rows:
        if not isinstance(r, dict) or r.get("repo") != AUTO_RELEASE_REPO or not isinstance(r.get("head"), str) or not AUTO_RELEASE_SHA_RE.fullmatch(r["head"]): continue
        rhead: str = r["head"]; raw_rd = r.get("data"); ev, rdata = r.get("event"), cast(dict[str, Any], raw_rd if isinstance(raw_rd, dict) else {})
        if ev == "auto_release_preflight_failed":
            pre_fails[rhead] = pre_fails.get(rhead, 0) + 1
            if pre_fails[rhead] >= AUTO_RELEASE_MAX_PREFLIGHT_RETRIES: seen.add(rhead)
        elif ev == "merged":
            if rdata.get("landed_base", rdata.get("base", "main")) == "main": merges.append({"repo": AUTO_RELEASE_REPO, "branch": "main", "head": rdata.get("merge_commit") or rhead, "pr": r.get("pr"), "merged_at": rdata.get("merged_at") or r.get("ts") or fallback_ts, **({"miss_at": rdata["miss_at"]} if rdata.get("miss_at") is not None else {})})
            else: non_main.add((r.get("pr"), rhead))
    return seen, non_main, merges, last_ok
