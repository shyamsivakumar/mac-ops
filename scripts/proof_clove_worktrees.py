#!/usr/bin/env python3
"""Proof for scripts/worktree_create.py: hermetic cases 1-4; `--live` adds a real clove clone on mac-ops."""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "worktree_create.py"
MAC_OPS = Path("/Users/shyamsivakumar/Code/mac-ops")


def run(cmd: list[str], *, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, capture_output=True, text=True, env=env, check=True)


def init_temp_repo(path: Path, remote_url: str | None = None) -> None:
    path.mkdir(parents=True, exist_ok=True)
    run(["git", "-C", str(path), "init", "-b", "main"])
    run(["git", "-C", str(path), "config", "user.email", "proof@example.invalid"])
    run(["git", "-C", str(path), "config", "user.name", "Proof"])
    (path / "README.md").write_text("proof\n", encoding="utf-8")
    run(["git", "-C", str(path), "add", "README.md"])
    run(["git", "-C", str(path), "commit", "-m", "init"])
    if remote_url:
        run(["git", "-C", str(path), "remote", "add", "origin", remote_url])


def main() -> int:
    base_env = {k: v for k, v in os.environ.items() if k != "CLOVE_WORKTREES"}

    with tempfile.TemporaryDirectory(prefix="proof-clove-wt-") as tmp_raw:
        tmp = Path(tmp_raw)

        # 1. Default OFF -> git-worktree fallback (flag_off)
        off_repo = tmp / "personal-off"
        init_temp_repo(off_repo)
        out1 = json.loads(run(
            [sys.executable, str(SCRIPT), "--repo", str(off_repo), "--branch", "clove-proof-off",
             "--base", "main", "--path", str(tmp / "wt-off"), "--json"],
            env=base_env,
        ).stdout)
        assert out1["backend"] == "git-worktree" and out1["fallback_reason"] == "flag_off", out1
        run(["git", "-C", str(off_repo), "worktree", "remove", out1["path"]])
        print("PASS 1 flag_off:", out1["backend"], out1["fallback_reason"])

        # 2. CLOVE_WORKTREES=1 on excluded repos (slash-eureka, cairn, strata) -> excluded_repo
        env_on = {**base_env, "CLOVE_WORKTREES": "1"}
        for name, remote in (
            ("slash-eureka/demo-app", "git@github.com:slash-eureka/demo-app.git"),
            ("cairn", None),
            ("strata", None),
        ):
            repo_dir = tmp / name
            init_temp_repo(repo_dir, remote)
            out = json.loads(run(
                [sys.executable, str(SCRIPT), "--repo", str(repo_dir), "--branch", "test-excl",
                 "--base", "main", "--path", str(tmp / f"wt-{name.replace('/', '-')}"), "--json"],
                env=env_on,
            ).stdout)
            assert out["backend"] == "git-worktree" and out["fallback_reason"] == "excluded_repo", out
            run(["git", "-C", str(repo_dir), "worktree", "remove", out["path"]])
            print(f"PASS 2 excluded ({name}):", out["backend"], out["fallback_reason"])

        # 3. CLOVE_WORKTREES=1 on un-inited personal repo -> repo_not_inited
        plain_repo = tmp / "personal-uninit"
        init_temp_repo(plain_repo)
        out3 = json.loads(run(
            [sys.executable, str(SCRIPT), "--repo", str(plain_repo), "--branch", "test-uninit",
             "--base", "main", "--path", str(tmp / "wt-uninit"), "--json"],
            env=env_on,
        ).stdout)
        assert out3["backend"] == "git-worktree" and out3["fallback_reason"] == "repo_not_inited", out3
        run(["git", "-C", str(plain_repo), "worktree", "remove", out3["path"]])
        print("PASS 3 repo_not_inited:", out3["backend"], out3["fallback_reason"])

        # 4. CLOVE_WORKTREES=1 when clove missing from PATH -> clove_missing
        env_no_clove = {**env_on, "PATH": "/usr/bin:/bin"}
        out4 = json.loads(run(
            [sys.executable, str(SCRIPT), "--repo", str(plain_repo), "--branch", "test-noclove",
             "--base", "main", "--path", str(tmp / "wt-noclove"), "--json"],
            env=env_no_clove,
        ).stdout)
        assert out4["backend"] == "git-worktree" and out4["fallback_reason"] == "clove_missing", out4
        run(["git", "-C", str(plain_repo), "worktree", "remove", out4["path"]])
        print("PASS 4 clove_missing:", out4["backend"], out4["fallback_reason"])

        # 6. Fake clove on PATH: managed repo, but `new` fails / returns junk -> clove_new_failed; --path -> path_requested
        fake_bin = tmp / "fakebin"
        fake_bin.mkdir()
        for mode, body in (("fail", 'echo "{\\"error\\": \\"boom\\"}"; exit 3'), ("junk", "echo not-json; exit 0")):
            fake = fake_bin / "clove"
            fake.write_text('#!/bin/sh\ncase "$*" in *"hook check"*) echo \'{"managed": true}\';; *) ' + body + ';; esac\n')
            fake.chmod(0o755)
            env_fake = {**env_on, "PATH": f"{fake_bin}:/usr/bin:/bin"}
            out6 = json.loads(run(
                [sys.executable, str(SCRIPT), "--repo", str(plain_repo), "--branch", f"test-{mode}",
                 "--base", "main", "--json"],
                env=env_fake,
            ).stdout)
            assert out6["backend"] == "git-worktree" and out6["fallback_reason"] == "clove_new_failed", out6
            run(["git", "-C", str(plain_repo), "worktree", "remove", out6["path"]])
            print(f"PASS 6 clove_new_failed ({mode}):", out6["backend"], out6["fallback_reason"])
        out7 = json.loads(run(
            [sys.executable, str(SCRIPT), "--repo", str(plain_repo), "--branch", "test-path",
             "--base", "main", "--path", str(tmp / "wt-path"), "--json"],
            env={**env_on, "PATH": f"{fake_bin}:/usr/bin:/bin"},
        ).stdout)
        assert out7["backend"] == "git-worktree" and out7["fallback_reason"] == "path_requested", out7
        assert Path(out7["path"]) == (tmp / "wt-path").resolve(), out7
        run(["git", "-C", str(plain_repo), "worktree", "remove", out7["path"]])
        print("PASS 7 path_requested:", out7["backend"], out7["fallback_reason"])

        # 5. CLOVE_WORKTREES=1 on clove-inited mac-ops -> clove backend, clean, no secrets, clean rm
        if "--live" in sys.argv[1:] and shutil.which("clove"):
            out5 = json.loads(run(
                [sys.executable, str(SCRIPT), "--repo", str(MAC_OPS), "--branch", "clove-proof-on",
                 "--base", "origin/main", "--json"],
                env=env_on,
            ).stdout)
            assert out5["backend"] == "clove" and out5["fallback_reason"] is None, out5
            clone_path = Path(out5["path"])
            assert run(["git", "-C", str(clone_path), "status", "--porcelain"]).stdout.strip() == ""
            secrets = [p.name for p in clone_path.rglob(".env*")]
            assert not secrets, secrets
            run(["clove", "-C", str(MAC_OPS), "rm", "clove-proof-on"])
            print("PASS 5 clove_enabled:", out5["backend"], out5["path"])

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
