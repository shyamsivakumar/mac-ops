"""Warm git worktree pool per repo with deps installed and main-move refresh."""
import fcntl, hashlib, json, os, shutil, subprocess, uuid
from pathlib import Path
OFF, DEFAULT_POOL = frozenset({"0", "false", "no", "off"}), Path.home() / ".local/state/mac-ops/worktree-pool"
LOCKFILES = ("package-lock.json", "pnpm-lock.yaml", "uv.lock", "pyproject.toml", "requirements.txt", "package.json")
def enabled(): return os.environ.get("WORKTREE_POOL", "on").strip().lower() not in OFF
def _git(cwd, *args, check=True):
    res = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, timeout=120, stdin=subprocess.DEVNULL)
    if check and res.returncode: raise RuntimeError(res.stderr.strip() or res.stdout.strip() or f"git {args[0]} failed")
    return res
def _resolve(repo, base_ref="origin/main", fetch=False):
    if not isinstance(repo, (str, os.PathLike)) or not str(repo) or "\x00" in str(repo): raise ValueError(f"invalid repo: {repo!r}")
    if not isinstance(base_ref, str) or not base_ref or base_ref.startswith("-") or "\x00" in base_ref: raise ValueError(f"invalid ref: {base_ref!r}")
    path = Path(repo).expanduser()
    if not path.is_dir() or _git(path, "rev-parse", "--git-dir", check=False).returncode: raise ValueError(f"not a git repository: {repo}")
    path = path.resolve()
    if fetch: _git(path, "fetch", "--quiet", "origin")
    sha = _git(path, "rev-parse", "--verify", "--end-of-options", f"{base_ref}^{{commit}}", check=False)
    if sha.returncode: raise ValueError(f"unknown ref {base_ref!r}")
    return path, sha.stdout.strip()
def _deps_hash(p): return hashlib.sha256(b"".join(n.encode() + b"\0" + (p / n).read_bytes() for n in LOCKFILES if (p / n).is_file())).hexdigest()
def _install_deps(wt, setup_cmd=None):
    if callable(setup_cmd): return setup_cmd(wt)
    cmd = setup_cmd or (["npm", "ci", "--no-audit", "--no-fund"] if (wt / "package-lock.json").is_file() and shutil.which("npm")
                        else ["npm", "install", "--no-audit", "--no-fund"] if (wt / "package.json").is_file() and shutil.which("npm")
                        else ["uv", "sync", "--frozen"] if (wt / "uv.lock").is_file() and shutil.which("uv") else None)
    if cmd is not None and (res := subprocess.run(list(cmd), cwd=wt, capture_output=True, text=True, timeout=300, stdin=subprocess.DEVNULL)).returncode:
        raise RuntimeError(res.stderr.strip() or res.stdout.strip() or "dep setup failed")
def _slot_root(repo, pool_dir=None):
    root = Path(pool_dir or os.environ.get("WORKTREE_POOL_DIR") or DEFAULT_POOL).expanduser().resolve() / f"{repo.name}-{hashlib.sha1(str(repo).encode()).hexdigest()[:8]}"
    root.mkdir(parents=True, exist_ok=True); return root
def _save(mp, wt, sha, dh):
    tmp = mp.with_suffix(".tmp"); tmp.write_text(json.dumps({"path": str(wt), "sha": sha, "deps_hash": dh, "deps_ready": True}), encoding="utf-8"); os.replace(tmp, mp)
def _drop(repo, wt, mp=None):
    if mp is not None: mp.unlink(missing_ok=True)
    if wt is not None: _git(repo, "worktree", "remove", "--force", str(wt), check=False); shutil.rmtree(wt, ignore_errors=True); _git(repo, "worktree", "prune", check=False)
def _create(repo, dest, sha, setup_cmd=None, branch=None):
    _git(repo, "worktree", "add", "--detach", str(dest), sha)
    try:
        _install_deps(dest, setup_cmd)
        if branch: _git(dest, "checkout", "-b", branch)
    except BaseException: _drop(repo, dest); raise
def _inspect(mp, root, sha):
    try: meta = json.loads(mp.read_text(encoding="utf-8"))
    except (OSError, ValueError): d = mp.with_suffix(""); return False, None, (d if not d.is_symlink() and d.is_dir() else None)
    raw = meta.get("path") if isinstance(meta, dict) else None; wt = Path(raw) if isinstance(raw, str) and raw else None
    wt = wt if wt is not None and not wt.is_symlink() and wt.is_dir() and wt.resolve().parent == root.resolve() else None
    ok = (wt is not None and isinstance(meta, dict) and meta.get("sha") == sha and meta.get("deps_ready") is True
          and _git(wt, "rev-parse", "HEAD", check=False).stdout.strip() == sha
          and _git(wt, "status", "--porcelain", check=False).stdout == "" and meta.get("deps_hash") == _deps_hash(wt))
    return ok, (meta if isinstance(meta, dict) else None), wt
def refresh(repo, *, count=1, base_ref="origin/main", pool_dir=None, setup_cmd=None, fetch=False):
    repo, sha = _resolve(repo, base_ref, fetch)
    if not isinstance(count, int) or isinstance(count, bool) or count < 0: raise ValueError(f"invalid count: {count!r}")
    root, ready, refreshed, created = _slot_root(repo, pool_dir), 0, 0, 0
    with (root / ".pool.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        for mp in sorted(root.glob("slot-*.json")):
            ok, meta, wt = _inspect(mp, root, sha)
            if ok: ready += 1; continue
            if wt is not None and _git(wt, "rev-parse", "--git-dir", check=False).returncode == 0:
                try:
                    _git(wt, "checkout", "--detach", "--force", sha); _git(wt, "clean", "-fd"); dh = _deps_hash(wt)
                    if not meta or meta.get("deps_hash") != dh or not meta.get("deps_ready"): _install_deps(wt, setup_cmd)
                    _save(mp, wt, sha, dh); ready += 1; refreshed += 1; continue
                except BaseException: _drop(repo, wt, mp); raise
            _drop(repo, wt, mp)
        while ready < count:
            wt = root / f"slot-{uuid.uuid4().hex[:8]}"; _create(repo, wt, sha, setup_cmd=setup_cmd)
            _save(wt.with_suffix(".json"), wt, sha, _deps_hash(wt)); ready += 1; created += 1
    return {"repo": str(repo), "sha": sha, "ready": ready, "refreshed": refreshed, "created": created}
warm = refresh
def take(repo, *, branch=None, base_ref="origin/main", pool_dir=None, setup_cmd=None, fetch=False):
    repo, sha = _resolve(repo, base_ref, fetch)
    if branch is not None and (not isinstance(branch, str) or not branch or branch.startswith("-") or "\x00" in branch or _git(repo, "check-ref-format", "--branch", branch, check=False).returncode): raise ValueError(f"invalid branch: {branch!r}")
    root, reason = _slot_root(repo, pool_dir), ("pool_empty" if enabled() else "flag_off")
    if enabled():
        with (root / ".pool.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            for mp in sorted(root.glob("slot-*.json")):
                ok, _, wt = _inspect(mp, root, sha)
                if not ok: _drop(repo, wt, mp); reason = "stale_pool"; continue
                mp.unlink()
                try:
                    if branch: _git(wt, "checkout", "-b", branch)
                except BaseException: _drop(repo, wt); raise
                return {"path": str(wt), "sha": sha, "source": "pool", "reason": None}
    fresh = root / f"fresh-{uuid.uuid4().hex[:8]}"; _create(repo, fresh, sha, setup_cmd=setup_cmd, branch=branch)
    return {"path": str(fresh), "sha": sha, "source": "fresh", "reason": reason}
