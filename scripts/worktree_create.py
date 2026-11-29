#!/usr/bin/env python3
"""Create a worktree via clove (CLOVE_WORKTREES=1) with git worktree fallback."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

EXCLUDED = {"slash-eureka", "action-underwriting-hub", "ascend-mcp", "cairn", "strata"}
TRUTHY = {"1", "true", "yes", "on"}


def is_excluded(repo: Path) -> bool:
    parts = {p.casefold() for p in repo.resolve().parts}
    if parts & EXCLUDED:
        return True
    res = subprocess.run(["git", "-C", str(repo), "config", "--get", "remote.origin.url"], capture_output=True, text=True, check=False)
    return any(tok in res.stdout.strip().casefold() for tok in EXCLUDED)


def try_clove(repo: Path, branch: str, base: str, dest: Path | None = None) -> tuple[dict | None, str | None]:
    if os.environ.get("CLOVE_WORKTREES", "").strip().lower() not in TRUTHY:
        return None, "flag_off"
    if is_excluded(repo):
        return None, "excluded_repo"
    if shutil.which("clove") is None:
        return None, "clove_missing"
    chk = subprocess.run(["clove", "-C", str(repo), "hook", "check"], capture_output=True, text=True, check=False)
    if chk.returncode != 0 or read_json(chk.stdout).get("managed") is not True:
        return None, "repo_not_inited"
    if dest is not None:
        return None, "path_requested"
    res = subprocess.run(["clove", "-C", str(repo), "new", "--json", "--base", base, "--", branch], capture_output=True, text=True, check=False)
    data = read_json(res.stdout)
    if res.returncode != 0 or not isinstance(data.get("path"), str) or not data["path"]:
        return None, "clove_new_failed"
    return {"backend": "clove", "path": data["path"], "branch": data.get("branch", branch),
            "repo": str(repo.resolve()), "fallback_reason": None}, None


def read_json(text: str) -> dict:
    try:
        data = json.loads(text)
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def git_worktree_add(repo: Path, branch: str, base: str, dest: Path | None, reason: str) -> dict:
    target = dest if dest is not None else Path(tempfile.mkdtemp(prefix=f"{repo.name}-wt-"))
    has_branch = subprocess.run(["git", "-C", str(repo), "show-ref", "--verify", "--quiet", f"refs/heads/{branch}"], check=False).returncode == 0
    cmd = ["git", "-C", str(repo), "worktree", "add"]
    cmd += [str(target), branch] if has_branch else ["-b", branch, str(target), base]
    res = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if res.returncode != 0:
        sys.stderr.write((res.stderr.strip() or "git worktree add failed") + "\n")
        raise SystemExit(res.returncode or 1)
    return {"backend": "git-worktree", "path": str(target.resolve()), "branch": branch,
            "repo": str(repo.resolve()), "fallback_reason": reason}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Create a worktree via clove (flagged) or git worktree add.")
    parser.add_argument("--repo", type=Path, default=Path.cwd())
    parser.add_argument("--branch", required=True)
    parser.add_argument("--base", default="origin/main")
    parser.add_argument("--path", type=Path, default=None)
    parser.add_argument("--json", action="store_true", dest="as_json")
    args = parser.parse_args(argv)
    repo = args.repo.expanduser().resolve()
    if not (repo / ".git").exists():
        sys.stderr.write(f"not a git repository: {repo}\n")
        return 2
    if subprocess.run(["git", "check-ref-format", "--branch", args.branch], capture_output=True, check=False).returncode != 0:
        sys.stderr.write(f"invalid branch name: {args.branch}\n")
        return 2
    created, reason = try_clove(repo, args.branch, args.base, args.path)
    if created is None:
        created = git_worktree_add(repo, args.branch, args.base, args.path, reason or "fallback")
    print(json.dumps(created) if args.as_json else created["path"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
