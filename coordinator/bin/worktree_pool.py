#!/usr/bin/env python3
"""Warm per-repo worktree pool with dependency setup and origin/main refresh."""
from __future__ import annotations
from contextlib import contextmanager
import fcntl, hashlib, json, os, re, shutil, subprocess, sys, uuid
from pathlib import Path

FLAG_ENV, OFF_VALUES = "WORKTREE_POOL", frozenset({"0", "false", "no", "off"})
DEFAULT_POOL_DIR, DEFAULT_BASE_REF = Path.home() / ".local/state/coordinator/worktree-pool", "origin/main"
SHARED_INSTALLER, SHA_RE = Path(__file__).resolve().parents[2] / "scripts/shared_npm_install.py", re.compile(r"^[0-9a-f]{40}$")
DEPS_MAP = ((("package-lock.json", "npm-shrinkwrap.json", "pnpm-lock.yaml", "bun.lock", "bun.lockb"), "node_modules"),
            (("uv.lock", "requirements.txt"), ".venv"), (("Podfile.lock",), "Pods"), (("Package.resolved",), ""))

def is_enabled() -> bool:
    return os.environ.get(FLAG_ENV, "1").strip().lower() not in OFF_VALUES

def _git(repo: Path, *args: str, check: bool = True, timeout: int = 120) -> subprocess.CompletedProcess:
    res = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL)
    if check and res.returncode != 0:
        raise RuntimeError((res.stderr or res.stdout).strip() or f"git {args[0]} failed")
    return res

def _repo_and_sha(repo: str | Path, base_ref: str, *, fetch: bool = False) -> tuple[Path, str]:
    cand = Path(repo).expanduser() if isinstance(repo, (str, Path)) and str(repo).strip() else None
    top = _git(cand, "rev-parse", "--show-toplevel", check=False, timeout=30) if cand and cand.is_dir() else None
    if top is None or top.returncode != 0 or not top.stdout.strip():
        raise ValueError(f"not a git repository: {repo}")
    if not isinstance(base_ref, str) or not base_ref or base_ref.startswith("-") or "\x00" in base_ref or any(c.isspace() for c in base_ref):
        raise ValueError(f"invalid base_ref: {base_ref!r}")
    root = Path(top.stdout.strip()).resolve()
    if fetch and _git(root, "config", "--get", "remote.origin.url", check=False, timeout=15).returncode == 0:
        _git(root, "fetch", "--prune", "origin", timeout=120)
    sha = _git(root, "rev-parse", "--verify", "--end-of-options", f"{base_ref}^{{commit}}", timeout=30).stdout.strip()
    if not SHA_RE.fullmatch(sha):
        raise ValueError(f"cannot resolve ref: {base_ref}")
    return root, sha

def _pool_root(repo: Path, pool_dir: str | Path | None = None) -> Path:
    base = Path(pool_dir) if pool_dir is not None else Path(os.environ.get("WORKTREE_POOL_DIR") or DEFAULT_POOL_DIR)
    return base.expanduser().resolve() / f"{repo.name}-{hashlib.sha256(str(repo).encode()).hexdigest()[:12]}"

@contextmanager
def _pool_lock(root: Path):
    (root / "ready").mkdir(parents=True, exist_ok=True)
    (root / "slots").mkdir(parents=True, exist_ok=True)
    with (root / ".pool.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield root / "ready", root / "slots"

def _remove(repo: Path, wt: Path | None = None, meta: Path | None = None, slots: Path | None = None) -> None:
    if wt is None and meta is not None:
        try:
            raw = json.loads(meta.read_text(encoding="utf-8")).get("path")
            wt = Path(raw) if isinstance(raw, str) and raw and (slots is None or slots.resolve() in Path(raw).resolve().parents) else None
        except (OSError, ValueError, AttributeError):
            wt = None
    if meta is not None:
        meta.unlink(missing_ok=True)
    if wt is not None and wt.exists():
        _git(repo, "worktree", "remove", "--force", str(wt), check=False, timeout=60); shutil.rmtree(wt, ignore_errors=True)
    _git(repo, "worktree", "prune", check=False, timeout=30)

def _slot_valid(meta: Path, slots: Path, target_sha: str) -> dict | None:
    try:
        data = json.loads(meta.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or data.get("sha") != target_sha or data.get("deps_ready") is not True or not isinstance(data.get("path"), str):
        return None
    wt, deps = Path(data["path"]), data.get("deps") if isinstance(data.get("deps"), str) else ""
    if not wt.is_dir() or slots.resolve() not in wt.resolve().parents or not (wt / ".git").exists() or (deps and not (wt / deps).exists()):
        return None
    st, allowed = _git(wt, "status", "--porcelain", check=False, timeout=30), ({f"?? {deps}", f"?? {deps}/"} if deps else set())
    if _git(wt, "rev-parse", "HEAD", check=False, timeout=15).stdout.strip() != target_sha or st.returncode != 0 or any(row not in allowed for row in st.stdout.splitlines() if row):
        return None
    return {"id": data.get("id", meta.stem), "path": str(wt), "sha": target_sha, "deps": deps, "deps_ready": True}

def _provision(repo: Path, sha: str, dest: Path, branch: str | None, deps_installer) -> str:
    _git(repo, "worktree", "add", *(["-b", branch, str(dest), sha] if branch else ["--detach", str(dest), sha]), timeout=120)
    try:
        deps = deps_installer(dest) if deps_installer is not None else next((m for fs, m in DEPS_MAP if any((dest / f).is_file() for f in fs)), None)
        if deps_installer is None and deps is not None:
            res = subprocess.run([sys.executable, str(SHARED_INSTALLER), str(dest)], capture_output=True, text=True, timeout=300, stdin=subprocess.DEVNULL)
            if res.returncode != 0:
                raise RuntimeError((res.stderr or res.stdout).strip() or "dependency install failed")
    except Exception:
        _remove(repo, dest); raise
    return deps if isinstance(deps, str) else ""

def refresh(repo: str | Path, *, size: int = 1, base_ref: str = DEFAULT_BASE_REF, pool_dir: str | Path | None = None, fetch: bool = True, deps_installer=None) -> list[dict]:
    if type(size) is not int or size < 1:
        raise ValueError(f"pool size must be a positive integer: {size!r}")
    repo_root, target_sha = _repo_and_sha(repo, base_ref, fetch=fetch)
    if not is_enabled():
        return []
    with _pool_lock(_pool_root(repo_root, pool_dir)) as (ready_dir, slots):
        for _ in range(2):
            valid, moved = [], False
            for meta in sorted(ready_dir.glob("*.json")):
                entry = _slot_valid(meta, slots, target_sha)
                valid.append(entry) if entry is not None and len(valid) < size else _remove(repo_root, meta=meta, slots=slots)
            while len(valid) < size:
                sid = f"{target_sha[:12]}-{uuid.uuid4().hex[:8]}"
                deps = _provision(repo_root, target_sha, slots / sid, None, deps_installer)
                if (latest := _repo_and_sha(repo_root, base_ref, fetch=False)[1]) != target_sha:
                    _remove(repo_root, slots / sid); target_sha, moved = latest, True; break
                entry = {"id": sid, "path": str(slots / sid), "sha": target_sha, "deps": deps, "deps_ready": True}
                (tmp := ready_dir / f".{sid}.tmp").write_text(json.dumps(entry), encoding="utf-8")
                os.replace(tmp, ready_dir / f"{sid}.json")
                valid.append(entry)
            if not moved:
                return valid
        return []

def take(repo: str | Path, *, branch: str | None = None, dest: str | Path | None = None, base_ref: str = DEFAULT_BASE_REF, pool_dir: str | Path | None = None, fetch: bool = False, deps_installer=None) -> dict:
    repo_root, target_sha = _repo_and_sha(repo, base_ref, fetch=fetch)
    if branch is not None and (not isinstance(branch, str) or not branch or branch.startswith("-") or "\x00" in branch or subprocess.run(["git", "check-ref-format", "--branch", branch], capture_output=True, stdin=subprocess.DEVNULL).returncode != 0 or _git(repo_root, "show-ref", "--verify", "--quiet", f"refs/heads/{branch}", check=False, timeout=15).returncode == 0):
        raise ValueError(f"invalid or existing branch: {branch!r}")
    dest_path = Path(dest).expanduser().resolve() if isinstance(dest, (str, Path)) and str(dest).strip() else None
    if dest is not None and (dest_path is None or os.path.lexists(dest_path)):
        raise ValueError(f"invalid or existing destination: {dest!r}")
    root, reason = _pool_root(repo_root, pool_dir), "flag_off"
    if is_enabled():
        with _pool_lock(root) as (ready_dir, slots):
            saw_stale = False
            for meta in sorted(ready_dir.glob("*.json")):
                if (entry := _slot_valid(meta, slots, target_sha)) is None:
                    saw_stale = True; _remove(repo_root, meta=meta, slots=slots); continue
                meta.unlink(); wt = Path(entry["path"])
                try:
                    if dest_path is not None:
                        dest_path.parent.mkdir(parents=True, exist_ok=True); _git(repo_root, "worktree", "move", str(wt), str(dest_path), timeout=60); wt = dest_path
                    if branch:
                        _git(wt, "checkout", "-b", branch, timeout=30)
                except Exception:
                    _remove(repo_root, wt); raise
                return {"path": str(wt), "sha": target_sha, "repo": str(repo_root), "branch": branch, "source": "pool", "deps": entry["deps"], "fallback_reason": None}
        reason = "stale_evicted" if saw_stale else "pool_empty"
    target = dest_path or root / "fresh" / f"{target_sha[:12]}-{uuid.uuid4().hex[:8]}"
    target.parent.mkdir(parents=True, exist_ok=True)
    return {"path": str(target), "sha": target_sha, "repo": str(repo_root), "branch": branch, "source": "fresh", "deps": _provision(repo_root, target_sha, target, branch, deps_installer), "fallback_reason": reason}
