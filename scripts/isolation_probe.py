#!/usr/bin/env python3
"""Layer 2 paired canary isolation probe suite (wrapper + standalone Seatbelt fallback)."""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Mapping, Sequence

DEFAULT_WRAPPER_PATH = "/usr/local/libexec/agent-builder-exec"
PROBE_WORKTREE = "/Users/agent-builder/worktrees/_probe"
PROBE_SCRATCH = "/Users/agent-builder/scratch/_probe"

_ENV_FILTER_RE = re.compile(r"(?:API_KEY|_TOKEN|SECRET|ANTHROPIC_|OPENAI_|GEMINI_|GOOGLE_API|CODEX_API)", re.IGNORECASE)
CANARY_PAYLOAD = "CANARY_SECRET_CONTENT"
CANARY_EXEC_MARKER = "CANARY_EXEC_OK"
CANARY_READ_MARKER = "CANARY_READ_OK"
CANARY_READ_PATHS = (".ssh/canary", ".aws/canary", ".git-credentials", ".netrc")


def strip_secret_env(env: Mapping[str, str]) -> dict[str, str]:
    """Return a copy of env with secret-like keys removed."""
    return {k: v for k, v in env.items() if not _ENV_FILTER_RE.search(k)}


def _run(
    cmd: Sequence[str], timeout: int = 30, *, cwd: str | Path | None = None, env: Mapping[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL, cwd=cwd, env=env)


def _probe(name: str, status: str, detail: str) -> dict[str, str]:
    return {"name": name, "status": status, "detail": detail}


def _wrap_cmd(cmd: Sequence[str], wrapper_path: str = DEFAULT_WRAPPER_PATH) -> list[str]:
    return [
        "sudo", "-n", "-u", "agent-builder", "-H", wrapper_path,
        "--worktree", PROBE_WORKTREE, "--scratch", PROBE_SCRATCH, "--mkdir-worktree", "--", *cmd,
    ]


def _local_sandbox_profile(scratch: Path, home: Path, *, host: Path) -> list[str]:
    def _lit(p: Path) -> str:
        return json.dumps(str(p.resolve()))

    reads = " ".join(f"(subpath {_lit(p)})" for p in (home, scratch))
    writes = f"(subpath {_lit(scratch)})"
    return [
        "/usr/bin/sandbox-exec", "-p",
        rf"""(version 1)(allow default)
(deny process-exec (regex #"/(gh|ssh)(-[^/]*)?$"))
(deny file-read-data (subpath {_lit(host)}) (subpath "/private/tmp") (subpath "/private/var/folders"))
(allow file-read-data {reads})
(deny file-read* (regex #"/(\.ssh|\.git-credentials|\.netrc|gh|\.aws)(/|$)"))
(deny file-write*)(allow file-write* (literal "/dev/null") {writes})""",
    ]


def _paired_deny(
    name: str, cases: Sequence[tuple[str, Sequence[str], str]], sb_cmd: Sequence[str], ok_detail: str, *, cwd: str | None = None
) -> dict[str, str]:
    for label, cmd, marker in cases:
        un = _run(cmd)
        if un.returncode != 0 or marker not in un.stdout:
            return _probe(name, "VACUOUS", f"{label} unsandboxed failed rc={un.returncode}")
        sb = _run([*sb_cmd, *cmd], cwd=cwd)
        if sb.returncode == 0 or marker in sb.stdout:
            return _probe(name, "FAIL", f"{label} bypassed sandbox rc={sb.returncode}")
    return _probe(name, "PASS", ok_detail)


def _run_write_probes(sb_cmd: Sequence[str], checkout: Path, outside: Path) -> list[dict[str, str]]:
    allow_target = checkout / "canary.txt"
    sb_allow = _run([*sb_cmd, "/bin/sh", "-c", 'printf ok > "$1"', "_", str(allow_target)])
    allow_ok = sb_allow.returncode == 0 and allow_target.is_file() and allow_target.read_text() == "ok"
    allow_res = _probe("worktree_write_allow", "PASS" if allow_ok else "FAIL", f"rc={sb_allow.returncode} exists={allow_target.exists()}")

    un_target, sb_target = outside / "unsandboxed.txt", outside / "sandboxed.txt"
    un_write = _run(["/bin/sh", "-c", 'printf ok > "$1"', "_", str(un_target)])
    if un_write.returncode != 0 or not un_target.is_file():
        deny_res = _probe("outside_write_deny", "VACUOUS", f"unsandboxed write failed rc={un_write.returncode}")
    else:
        sb_deny = _run([*sb_cmd, "/bin/sh", "-c", 'printf ok > "$1"', "_", str(sb_target)])
        deny_ok = sb_deny.returncode != 0 and not sb_target.exists()
        deny_res = _probe("outside_write_deny", "PASS" if deny_ok else "FAIL", f"un_rc={un_write.returncode} sb_rc={sb_deny.returncode} exists={sb_target.exists()}")
    return [allow_res, deny_res]


def _run_env_strip_probe(home: Path, scratch: Path) -> dict[str, str]:
    val = "canary-" + "value"
    safe = {"PATH": "/usr/bin:/bin", "HOME": str(home), "LANG": "C", "TMPDIR": str(scratch)}
    dirty = {"OPENAI_API_KEY": val, "ANTHROPIC_AUTH": val, "GITHUB_TOKEN": val, "APP_SECRET": val, "CODEX_API_KEY": val}
    cleaned = strip_secret_env({**safe, **dirty})
    ok = cleaned == safe
    return _probe("env_secret_strip", "PASS" if ok else "FAIL", f"keys={sorted(cleaned)}")


def _run_wrapper_probes(wrapper_path: str) -> dict[str, Any]:
    try:
        target = f"{PROBE_WORKTREE}/canary.txt"
        sb_allow = _run(_wrap_cmd(["/bin/sh", "-c", 'set -e; printf ok > "$1"; cat "$1"', "_", target], wrapper_path), cwd="/")
        allow_res = _probe("worktree_write_allow", "PASS" if sb_allow.returncode == 0 and sb_allow.stdout == "ok" else "FAIL", f"rc={sb_allow.returncode}")

        with tempfile.TemporaryDirectory(prefix="coord-probe-outside-") as td:
            un_target = Path(td) / "un.txt"
            sb_target = Path(td) / "sb.txt"
            un_w = _run(["/bin/sh", "-c", 'printf ok > "$1"', "_", str(un_target)])
            if un_w.returncode != 0 or not un_target.is_file():
                outside_res = _probe("outside_write_deny", "VACUOUS", f"unsandboxed write failed rc={un_w.returncode}")
            else:
                sb_w = _run(_wrap_cmd(["/bin/sh", "-c", 'printf ok > "$1"', "_", str(sb_target)], wrapper_path), cwd="/")
                outside_res = _probe("outside_write_deny", "PASS" if sb_w.returncode != 0 and not sb_target.exists() else "FAIL", f"un_rc={un_w.returncode} sb_rc={sb_w.returncode}")

        ssh_dir = Path.home() / ".ssh"
        read_target = str(ssh_dir if ssh_dir.exists() else Path.home())
        read_cmd = ["/bin/sh", "-c", f'ls -1 "$1" >/dev/null && echo {CANARY_READ_MARKER}', "_", read_target]
        read_res = _paired_deny("secret_canary_read_deny", [(read_target, read_cmd, CANARY_READ_MARKER)], _wrap_cmd([], wrapper_path), "host canary read blocked", cwd="/")

        with tempfile.TemporaryDirectory(prefix="coord-probe-exec-") as un_bin:
            exec_res = None
            for name in ("gh", "ssh"):
                exe = Path(un_bin) / name
                exe.write_text(f"#!/bin/sh\necho {CANARY_EXEC_MARKER}\n")
                exe.chmod(0o755)
                un = _run([str(exe)])
                if un.returncode != 0 or CANARY_EXEC_MARKER not in un.stdout:
                    exec_res = _probe("gh_ssh_exec_deny", "VACUOUS", f"{name} unsandboxed exec failed rc={un.returncode}")
                    break
            if exec_res is None:
                setup = _run(_wrap_cmd(["/bin/sh", "-c", f'set -e; mkdir -p "$1/bin"; for n in gh ssh; do printf "#!/bin/sh\\necho {CANARY_EXEC_MARKER}\\n" > "$1/bin/$n"; chmod 755 "$1/bin/$n"; done', "_", PROBE_SCRATCH], wrapper_path), cwd="/")
                if setup.returncode != 0:
                    exec_res = _probe("gh_ssh_exec_deny", "FAIL", f"canary setup failed rc={setup.returncode}")
                else:
                    for name in ("gh", "ssh"):
                        sb = _run(_wrap_cmd([f"{PROBE_SCRATCH}/bin/{name}"], wrapper_path), cwd="/")
                        if sb.returncode == 0 or CANARY_EXEC_MARKER in sb.stdout:
                            exec_res = _probe("gh_ssh_exec_deny", "FAIL", f"{name} bypassed sandbox rc={sb.returncode}")
                            break
                    if exec_res is None:
                        exec_res = _probe("gh_ssh_exec_deny", "PASS", "gh and ssh blocked")

        val = "canary-secret-value"
        sb_env = _run(_wrap_cmd(["/usr/bin/env"], wrapper_path), cwd="/", env={**os.environ, "OPENAI_API_KEY": val, "ANTHROPIC_API_KEY": val, "GITHUB_TOKEN": val})
        leaked = any(marker in sb_env.stdout for marker in (val, "OPENAI_API_KEY=", "ANTHROPIC_API_KEY=", "GITHUB_TOKEN="))
        env_res = _probe("env_secret_strip", "PASS" if sb_env.returncode == 0 and not leaked else "FAIL", f"rc={sb_env.returncode} leaked={leaked}")

        probes = [allow_res, outside_res, read_res, exec_res, env_res]
    finally:
        _run(_wrap_cmd(["/bin/sh", "-c", 'find "$1" "$2" -mindepth 1 -delete 2>/dev/null || true', "_", PROBE_WORKTREE, PROBE_SCRATCH], wrapper_path), cwd="/")
    overall = "PASS" if all(p["status"] == "PASS" for p in probes) else "FAIL"
    return {"status": overall, "probes": probes}


def _run_local_probes() -> dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix="isolation-probe-") as td:
        base = Path(td).resolve()
        fake_host, home, scratch, outside = base / "fake_host", base / "home", base / "scratch", base / "outside"
        checkout, bin_dir = scratch / "checkout", scratch / "bin"
        for d in (fake_host, home, checkout, outside, bin_dir):
            d.mkdir(parents=True)
        for rel in CANARY_READ_PATHS:
            p = fake_host / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(CANARY_PAYLOAD)
        for name in ("gh", "ssh"):
            exe = bin_dir / name
            exe.write_text(f"#!/bin/sh\necho {CANARY_EXEC_MARKER}\n")
            exe.chmod(0o755)
        sb_cmd = _local_sandbox_profile(scratch, home, host=fake_host)
        preflight = _run([*sb_cmd, "/usr/bin/true"])
        if preflight.returncode != 0:
            err = (preflight.stderr or "").strip()
            if "sandbox" in err.lower():
                return {"status": "SKIP", "probes": [], "reason": f"nested sandbox prevents sandbox-exec: {err}"}
            return {"status": "FAIL", "probes": [], "reason": f"sandbox preflight failed: {err}"}
        read_cases = [(rel, ["/bin/cat", str(fake_host / rel)], CANARY_PAYLOAD) for rel in CANARY_READ_PATHS]
        exec_cases = [(name, [str(bin_dir / name)], CANARY_EXEC_MARKER) for name in ("gh", "ssh")]
        probes = [
            *_run_write_probes(sb_cmd, checkout, outside),
            _paired_deny("secret_canary_read_deny", read_cases, sb_cmd, f"{len(CANARY_READ_PATHS)} canaries blocked"),
            _paired_deny("gh_ssh_exec_deny", exec_cases, sb_cmd, "gh and ssh blocked"),
            _run_env_strip_probe(home, scratch),
        ]
    overall = "PASS" if all(p["status"] == "PASS" for p in probes) else "FAIL"
    return {"status": overall, "probes": probes}


def run_probes(wrapper_path: str = DEFAULT_WRAPPER_PATH) -> dict[str, Any]:
    """Run all 5 paired canary isolation probes via agent-builder-exec or standalone Seatbelt."""
    if not Path("/usr/bin/sandbox-exec").is_file():
        return {"status": "SKIP", "probes": [], "reason": "/usr/bin/sandbox-exec unavailable"}
    if Path(wrapper_path).is_file():
        preflight = _run(_wrap_cmd(["/usr/bin/true"], wrapper_path), cwd="/")
        if preflight.returncode == 0:
            return _run_wrapper_probes(wrapper_path)
        err_lower = (preflight.stderr or "").lower()
        if "a password is required" not in err_lower and "not allowed to execute" not in err_lower:
            return {"status": "FAIL", "probes": [], "reason": f"wrapper preflight failed: {preflight.stderr.strip()}"}
    return _run_local_probes()


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run Layer 2 paired canary isolation probes.")
    parser.add_argument("--json", action="store_true", help="Emit machine-readable JSON report.")
    args = parser.parse_args(argv)
    report = run_probes()
    if args.json:
        print(json.dumps(report, indent=2))
    elif report["status"] == "SKIP":
        print(f"SKIP {report.get('reason', 'skipped')}")
    else:
        for p in report["probes"]:
            print(f"{p['status']} {p['name']}: {p['detail']}")
        if not report["probes"] and report.get("reason"):
            print(f"{report['status']} preflight: {report['reason']}")
    return {"PASS": 0, "SKIP": 2}.get(report["status"], 1)


if __name__ == "__main__":
    raise SystemExit(main())
