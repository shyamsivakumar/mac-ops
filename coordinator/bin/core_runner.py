"""Tier-0 stdlib-only worktree pool and runner workspace core."""
from __future__ import annotations
from collections.abc import Callable, Iterator
from contextlib import contextmanager
import fcntl, hashlib, json, os, re, shutil, subprocess, sys, uuid
from pathlib import Path
from typing import Any

FLAG_ENV, OFF_VALUES = "WORKTREE_POOL", frozenset({"0", "false", "no", "off"})
DEFAULT_POOL_DIR, DEFAULT_BASE_REF = Path.home() / ".local/state/coordinator/worktree-pool", "origin/main"
SHARED_INSTALLER, SHA_RE, SLOT_RE = Path(__file__).resolve().parents[2] / "scripts/shared_npm_install.py", re.compile(r"^[0-9a-f]{40}$"), re.compile(r"^[0-9a-f]{12}-[0-9a-f]{8}$")
DEPS_MAP: tuple[tuple[tuple[str, ...], str], ...] = ((("package-lock.json", "npm-shrinkwrap.json", "pnpm-lock.yaml", "bun.lock", "bun.lockb"), "node_modules"), (("uv.lock", "requirements.txt"), ".venv"), (("Podfile.lock",), "Pods"), (("Package.resolved",), ".build"))

def is_enabled() -> bool: return os.environ.get(FLAG_ENV, "1").strip().lower() not in OFF_VALUES

def _git(repo: Path, *args: str, check: bool = True, timeout: int = 120) -> subprocess.CompletedProcess[str]:
    res = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL)
    if check and res.returncode != 0: raise RuntimeError((res.stderr or res.stdout).strip() or f"git {args[0]} failed")
    return res
def _validate_repo(repo: str | Path) -> Path:
    cand = Path(repo).expanduser() if isinstance(repo, (str, Path)) and str(repo).strip() else None
    top = _git(cand, "rev-parse", "--show-toplevel", check=False, timeout=30) if cand and cand.is_dir() else None
    if top is None or top.returncode != 0 or not top.stdout.strip(): raise ValueError(f"not a git repository: {repo}")
    return Path(top.stdout.strip()).resolve()
def _resolve_sha(repo: Path, base_ref: str, *, fetch: bool = False) -> str:
    if not isinstance(base_ref, str) or not base_ref or base_ref.startswith("-") or "\x00" in base_ref or any(c.isspace() for c in base_ref): raise ValueError(f"invalid base_ref: {base_ref!r}")
    if fetch and _git(repo, "config", "--get", "remote.origin.url", check=False, timeout=15).returncode == 0: _git(repo, "fetch", "--prune", "origin", timeout=120)
    sha = _git(repo, "rev-parse", "--verify", "--end-of-options", f"{base_ref}^{{commit}}", timeout=30).stdout.strip()
    if not SHA_RE.fullmatch(sha): raise ValueError(f"cannot resolve ref: {base_ref}")
    return sha
def _pool_root(repo: Path, pool_dir: str | Path | None = None) -> Path:
    base = (Path(pool_dir) if pool_dir is not None else Path(os.environ.get("WORKTREE_POOL_DIR") or DEFAULT_POOL_DIR)).expanduser()
    if base.is_symlink(): raise ValueError(f"symlinked pool directory: {base}")
    return base.resolve() / f"{repo.name}-{hashlib.sha256(str(repo).encode()).hexdigest()[:12]}"
@contextmanager
def _pool_lock(root: Path) -> Iterator[tuple[Path, Path, Path]]:
    subs = [root / name for name in ("ready", "slots", "claimed", "fresh")]
    if root.is_symlink() or any(p.is_symlink() for p in subs): raise ValueError(f"symlinked pool directory: {root}")
    for p in subs: p.mkdir(parents=True, exist_ok=True)
    with (root / ".pool.lock").open("a") as lock: fcntl.flock(lock, fcntl.LOCK_EX); yield subs[0], subs[1], subs[2]
def _expected_deps(wt: Path) -> str: return next((m for fs, m in DEPS_MAP if any((wt / f).is_file() for f in fs)), "")
def _deps_clean(wt: Path, deps: str) -> bool:
    if deps and (Path(deps).is_absolute() or (wt / deps).is_symlink() or not (wt / deps).is_dir() or wt.resolve() not in (wt / deps).resolve().parents): return False
    st, allowed = _git(wt, "status", "--porcelain", check=False, timeout=30), ({f"?? {deps}", f"?? {deps}/"} if deps else set())
    return st.returncode == 0 and all(row in allowed for row in st.stdout.splitlines() if row)
def _remove(repo: Path, wt: Path | None = None, meta: Path | None = None) -> None:
    if meta is not None: meta.unlink(missing_ok=True)
    if wt is not None and not wt.is_symlink() and wt.exists():
        _git(repo, "worktree", "remove", "--force", str(wt), check=False, timeout=60); shutil.rmtree(wt, ignore_errors=True)
    _git(repo, "worktree", "prune", check=False, timeout=30)
def _slot_valid(meta: Path, slots: Path, claimed: Path, target_sha: str) -> dict[str, Any] | None:
    if not SLOT_RE.fullmatch(meta.stem) or (claimed / meta.name).exists(): return None
    try: data = json.loads(meta.read_text(encoding="utf-8"))
    except (OSError, ValueError): return None
    wt = slots / meta.stem
    if not isinstance(data, dict) or data.get("id") != meta.stem or data.get("sha") != target_sha or data.get("deps_ready") is not True or data.get("path") != str(wt) or wt.is_symlink() or not wt.is_dir() or not (wt / ".git").exists(): return None
    expected, deps = _expected_deps(wt), data.get("deps")
    if not isinstance(deps, str) or (expected and deps != expected) or not _deps_clean(wt, deps) or _git(wt, "rev-parse", "HEAD", check=False, timeout=15).stdout.strip() != target_sha: return None
    return {"id": meta.stem, "path": str(wt), "sha": target_sha, "deps": deps, "deps_ready": True}
def _provision(repo: Path, sha: str, dest: Path, deps_installer: Callable[[Path], object] | None) -> str:
    _git(repo, "worktree", "add", "--detach", str(dest), sha, timeout=120)
    try:
        expected = _expected_deps(dest)
        deps = (d if isinstance(d := deps_installer(dest), str) else "") if deps_installer is not None else expected
        if deps_installer is None and expected:
            res = subprocess.run([sys.executable, str(SHARED_INSTALLER), str(dest)], capture_output=True, text=True, timeout=300, stdin=subprocess.DEVNULL)
            if res.returncode != 0: raise RuntimeError((res.stderr or res.stdout).strip() or "dependency install failed")
        if (expected and deps != expected) or not _deps_clean(dest, deps): raise RuntimeError("worktree dependencies or cleanliness check failed after install")
    except Exception: _remove(repo, dest); raise
    return deps
def _assert_new_branch(repo: Path, branch: str | None) -> None:
    if branch and _git(repo, "show-ref", "--verify", "--quiet", f"refs/heads/{branch}", check=False, timeout=15).returncode == 0: raise ValueError(f"branch already exists: {branch}")

def refresh(repo: str | Path, *, size: int = 1, base_ref: str = DEFAULT_BASE_REF, pool_dir: str | Path | None = None, fetch: bool = True, deps_installer: Callable[[Path], object] | None = None) -> list[dict[str, Any]]:
    if type(size) is not int or size < 1: raise ValueError(f"pool size must be a positive integer: {size!r}")
    repo_root = _validate_repo(repo)
    if not is_enabled(): return []
    with _pool_lock(_pool_root(repo_root, pool_dir)) as (ready_dir, slots, claimed):
        target_sha = _resolve_sha(repo_root, base_ref, fetch=fetch)
        for _ in range(2):
            valid: list[dict[str, Any]] = []; moved = False
            for meta in sorted(ready_dir.glob("*.json")):
                entry = _slot_valid(meta, slots, claimed, target_sha)
                valid.append(entry) if entry is not None and len(valid) < size else meta.unlink(missing_ok=True)
            keep = {str(e["id"]) for e in valid}
            for child in sorted(slots.iterdir()):
                if child.name not in keep and not (claimed / f"{child.name}.json").exists(): _remove(repo_root, child)
            while len(valid) < size:
                sid = f"{target_sha[:12]}-{uuid.uuid4().hex[:8]}"; wt = slots / sid
                deps = _provision(repo_root, target_sha, wt, deps_installer)
                if (latest := _resolve_sha(repo_root, base_ref, fetch=False)) != target_sha:
                    _remove(repo_root, wt); target_sha, moved = latest, True; break
                entry, tmp = {"id": sid, "path": str(wt), "sha": target_sha, "deps": deps, "deps_ready": True}, ready_dir / f".{sid}.tmp"
                try: tmp.write_text(json.dumps(entry), encoding="utf-8"); os.replace(tmp, ready_dir / f"{sid}.json")
                except Exception: _remove(repo_root, wt, tmp); raise
                valid.append(entry)
            if not moved and (latest := _resolve_sha(repo_root, base_ref, fetch=False)) == target_sha: return valid
            target_sha = latest
        return []

def take(repo: str | Path, *, branch: str | None = None, dest: str | Path | None = None, base_ref: str = DEFAULT_BASE_REF, pool_dir: str | Path | None = None, fetch: bool = False, deps_installer: Callable[[Path], object] | None = None) -> dict[str, Any]:
    repo_root = _validate_repo(repo)
    if branch is not None and (not isinstance(branch, str) or not branch or branch.startswith("-") or "\x00" in branch or subprocess.run(["git", "check-ref-format", "--branch", branch], capture_output=True, stdin=subprocess.DEVNULL).returncode != 0): raise ValueError(f"invalid branch: {branch!r}")
    raw_dest = Path(dest).expanduser() if isinstance(dest, (str, Path)) and str(dest).strip() else None
    if dest is not None and (raw_dest is None or os.path.lexists(raw_dest) or raw_dest.resolve().exists()): raise ValueError(f"invalid or existing destination: {dest!r}")
    dest_path, root, reason = (raw_dest.resolve() if raw_dest is not None else None), _pool_root(repo_root, pool_dir), "flag_off"
    if is_enabled():
        with _pool_lock(root) as (ready_dir, slots, claimed):
            target_sha, saw_stale = _resolve_sha(repo_root, base_ref, fetch=fetch), False; _assert_new_branch(repo_root, branch)
            for meta in sorted(ready_dir.glob("*.json")):
                if (entry := _slot_valid(meta, slots, claimed, target_sha)) is None:
                    saw_stale = True; meta.unlink(missing_ok=True)
                    if SLOT_RE.fullmatch(meta.stem) and not (claimed / meta.name).exists(): _remove(repo_root, slots / meta.stem)
                    continue
                if dest_path is not None and entry["deps"] == ".venv": reason = "non_relocatable_dest"; break
                if _resolve_sha(repo_root, base_ref, fetch=False) != target_sha:
                    saw_stale = True; _remove(repo_root, slots / str(entry["id"]), meta); break
                wt, claim_file = Path(str(entry["path"])), claimed / meta.name
                try:
                    if entry["deps"] == ".venv": os.replace(meta, claim_file)
                    else:
                        meta.unlink(); dst = dest_path or (claimed / str(entry["id"])); dst.parent.mkdir(parents=True, exist_ok=True)
                        _git(repo_root, "worktree", "move", str(wt), str(dst), timeout=60); wt = dst
                    if branch: _git(wt, "checkout", "-b", branch, timeout=30)
                except Exception: _remove(repo_root, wt, claim_file); raise
                return {"path": str(wt), "sha": target_sha, "repo": str(repo_root), "branch": branch, "source": "pool", "deps": entry["deps"], "fallback_reason": None}
            reason = reason if reason != "flag_off" else ("stale_evicted" if saw_stale else "pool_empty")
    for _ in range(2):
        target_sha = _resolve_sha(repo_root, base_ref, fetch=fetch if reason == "flag_off" else False); _assert_new_branch(repo_root, branch)
        target = dest_path or root / "fresh" / f"{target_sha[:12]}-{uuid.uuid4().hex[:8]}"; target.parent.mkdir(parents=True, exist_ok=True)
        deps = _provision(repo_root, target_sha, target, deps_installer)
        if _resolve_sha(repo_root, base_ref, fetch=False) != target_sha: _remove(repo_root, target); continue
        if branch:
            try: _git(target, "checkout", "-b", branch, timeout=30)
            except Exception: _remove(repo_root, target); raise
        return {"path": str(target), "sha": target_sha, "repo": str(repo_root), "branch": branch, "source": "fresh", "deps": deps, "fallback_reason": reason}
    raise RuntimeError(f"{base_ref} moved repeatedly during fresh worktree provisioning")
