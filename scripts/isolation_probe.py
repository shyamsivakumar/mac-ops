#!/usr/bin/env python3
"""Layer 2 paired canary isolation probe suite for core_runner.sandbox_profile."""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Mapping, Sequence

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from coordinator.tools.core_runner import sandbox_profile

_ENV_FILTER_RE = re.compile(r"(?:API_KEY|_TOKEN|SECRET|ANTHROPIC_|OPENAI_|CODEX_API)")
CANARY_PAYLOAD = "CANARY_SECRET_CONTENT"
CANARY_EXEC_MARKER = "CANARY_EXEC_OK"
CANARY_READ_PATHS = (".ssh/canary", ".aws/canary", ".git-credentials", ".netrc")


def strip_secret_env(env: Mapping[str, str]) -> dict[str, str]:
    """Return a copy of env with secret-like keys removed."""
    return {k: v for k, v in env.items() if not _ENV_FILTER_RE.search(k)}


def _run(cmd: Sequence[str], timeout: int = 30) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL)


def _probe(name: str, status: str, detail: str) -> dict[str, str]:
    return {"name": name, "status": status, "detail": detail}


def _paired_deny(
    name: str, cases: Sequence[tuple[str, Sequence[str], str]], sb_cmd: Sequence[str], ok_detail: str
) -> dict[str, str]:
    for label, cmd, marker in cases:
        un = _run(cmd)
        if un.returncode != 0 or marker not in un.stdout:
            return _probe(name, "VACUOUS", f"{label} unsandboxed failed rc={un.returncode}")
        sb = _run([*sb_cmd, *cmd])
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


def run_probes() -> dict[str, Any]:
    """Run all 5 paired canary isolation probes inside an isolated temp directory."""
    if not Path("/usr/bin/sandbox-exec").is_file():
        return {"status": "SKIP", "probes": [], "reason": "/usr/bin/sandbox-exec unavailable"}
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
        sb_cmd = sandbox_profile(scratch, home, allow_checkout_write=True, allow_git_exec=True, host=fake_host)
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
