#!/usr/bin/env python3
"""Poll m1 over bounded SSH and emit a runner_health row into the local coordinator journal."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import fcntl
import json
import math
import os
from pathlib import Path
import shlex
import subprocess
import sys
import time
from typing import Any, Dict, Optional, Sequence, Tuple

DEFAULT_HOST = os.environ.get("COORD_REMOTE_HOST", "m1")
DEFAULT_ADMISSION_LOAD = 12.0
DEFAULT_HEAVY_CAP = 2
SSH_CONNECT_TIMEOUT_SECONDS = 5
SSH_SUBPROCESS_TIMEOUT_SECONDS = 10
DEFAULT_JOURNAL_DIR = Path.home() / ".local" / "state" / "coordinator" / "journal"

REMOTE_PROBE_SCRIPT = """
import glob, json, os, subprocess
loadavg = subprocess.check_output(["sysctl", "-n", "vm.loadavg"], text=True).strip()
ncpu = subprocess.check_output(["sysctl", "-n", "hw.ncpu"], text=True).strip()
state_dirs = [os.path.expanduser(p) for p in ("~/.local/state/coordinator", "~/.local/state/mac-ops")]
heavy_cap = None
for sd in state_dirs:
    cap_path = os.path.join(sd, "capacity.json")
    if os.path.exists(cap_path):
        try:
            with open(cap_path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            if isinstance(data, dict):
                heavy_cap = data.get("heavy_slots")
                break
        except (OSError, ValueError):
            heavy_cap = None
heavy_live = 0
for sd in state_dirs:
    for rec_path in glob.glob(os.path.join(sd, "heavy-jobs/*/record.json")):
        try:
            with open(rec_path, "r", encoding="utf-8") as fh:
                rec = json.load(fh)
            if isinstance(rec, dict) and rec.get("state") == "running":
                heavy_live += 1
        except (OSError, ValueError):
            pass
print(json.dumps({"loadavg": loadavg, "ncpu": ncpu, "heavy_cap": heavy_cap, "heavy_live": heavy_live}))
""".strip()


def default_admission_load(runners_path: Optional[Path] = None) -> float:
    """Resolve default m1 admission_load from runners.json or fall back to 12.0."""
    candidates = [runners_path] if runners_path is not None else [
        Path.home() / ".coordinator" / "runners.json",
        Path(__file__).resolve().parents[1] / "coordinator" / "config" / "runners.json",
    ]
    for path in candidates:
        if path is None or not path.is_file():
            continue
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(raw, dict):
            continue
        runners = raw.get("runners") if isinstance(raw.get("runners"), dict) else raw
        m1_cfg = runners.get("m1") if isinstance(runners, dict) else None
        if isinstance(m1_cfg, dict):
            val = m1_cfg.get("admission_load")
            if isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(val):
                return float(val)
    return DEFAULT_ADMISSION_LOAD


def _parse_loadavg(raw: Any) -> float:
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        val = float(raw)
    elif isinstance(raw, str):
        cleaned = raw.replace("{", " ").replace("}", " ").strip()
        parts = cleaned.split()
        if not parts:
            raise ValueError("empty vm.loadavg")
        val = float(parts[0])
    else:
        raise ValueError("invalid vm.loadavg")
    if not math.isfinite(val) or val < 0:
        raise ValueError("non-finite loadavg")
    return round(val, 2)


def _parse_cpus(raw: Any) -> int:
    if isinstance(raw, bool):
        raise ValueError("invalid hw.ncpu")
    if isinstance(raw, int):
        cpus = raw
    elif isinstance(raw, str) and raw.strip():
        cpus = int(raw.strip())
    else:
        raise ValueError("invalid hw.ncpu")
    if cpus < 1:
        raise ValueError("hw.ncpu < 1")
    return cpus


def _parse_heavy_cap(raw: Any, fallback: int = DEFAULT_HEAVY_CAP) -> int:
    if isinstance(raw, bool) or raw is None:
        return fallback
    if isinstance(raw, int) and raw >= 0:
        return raw
    return fallback


def _parse_heavy_live(raw: Any) -> int:
    if isinstance(raw, bool):
        raise ValueError("invalid heavy_live")
    if isinstance(raw, int):
        live = raw
    elif isinstance(raw, str) and raw.strip():
        live = int(raw.strip())
    else:
        raise ValueError("invalid heavy_live")
    if live < 0:
        raise ValueError("heavy_live < 0")
    return live


def parse_probe_output(raw_stdout: str) -> Dict[str, Any]:
    """Parse JSON probe output from m1 into normalized health metrics."""
    text = raw_stdout.strip()
    if not text:
        raise ValueError("empty probe output")
    payload = json.loads(text)
    if not isinstance(payload, dict):
        raise ValueError("probe output is not a JSON object")
    load = _parse_loadavg(payload.get("loadavg"))
    cpus = _parse_cpus(payload.get("ncpu"))
    heavy_cap = _parse_heavy_cap(payload.get("heavy_cap"), fallback=DEFAULT_HEAVY_CAP)
    heavy_live = _parse_heavy_live(payload.get("heavy_live"))
    heavy_free = max(0, heavy_cap - heavy_live)
    return {
        "load": load,
        "cpus": cpus,
        "heavy_live": heavy_live,
        "heavy_cap": heavy_cap,
        "heavy_free": heavy_free,
    }


def _short_error(err: BaseException) -> str:
    msg = str(err).strip().splitlines()[0] if str(err).strip() else type(err).__name__
    return msg[:160]


def build_health_row(
    ts: float,
    metrics: Dict[str, Any],
    admission_load: float,
) -> Dict[str, Any]:
    """Build a v1 runner_health journal row for an available m1 probe."""
    load = float(metrics["load"])
    return {
        "v": 1,
        "ts": ts,
        "event": "runner_health",
        "actor": "m1-health",
        "data": {
            "runner": "m1",
            "load": load,
            "cpus": int(metrics["cpus"]),
            "admission_load": admission_load,
            "overloaded": load > admission_load,
            "heavy_live": int(metrics["heavy_live"]),
            "heavy_cap": int(metrics["heavy_cap"]),
            "heavy_free": int(metrics["heavy_free"]),
            "available": True,
        },
        "repo": None,
        "ticket": None,
        "pr": None,
        "head": None,
        "thread": None,
        "item": None,
        "attempt": None,
        "kind": None,
        "model": None,
        "arm": None,
    }


def build_unhealthy_row(ts: float, reason: str) -> Dict[str, Any]:
    """Build a fail-closed v1 runner_health journal row when probing m1 fails."""
    return {
        "v": 1,
        "ts": ts,
        "event": "runner_health",
        "actor": "m1-health",
        "data": {
            "runner": "m1",
            "available": False,
            "reason": reason,
        },
        "repo": None,
        "ticket": None,
        "pr": None,
        "head": None,
        "thread": None,
        "item": None,
        "attempt": None,
        "kind": None,
        "model": None,
        "arm": None,
    }


def probe_m1(
    host: str = DEFAULT_HOST,
    admission_load: float = DEFAULT_ADMISSION_LOAD,
    *,
    now: Optional[float] = None,
) -> Tuple[Dict[str, Any], Optional[str]]:
    """Run one bounded SSH probe to m1 and return (journal_row, error_warning)."""
    ts = round(time.time() if now is None else now, 3)
    cmd = [
        "ssh",
        "-o",
        "BatchMode=yes",
        "-o",
        f"ConnectTimeout={SSH_CONNECT_TIMEOUT_SECONDS}",
        host,
        f"/usr/bin/python3 -c {shlex.quote(REMOTE_PROBE_SCRIPT)}",
    ]
    try:
        proc = subprocess.run(
            cmd,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=SSH_SUBPROCESS_TIMEOUT_SECONDS,
            check=False,
        )
    except subprocess.TimeoutExpired:
        reason = f"ssh_timeout_{SSH_SUBPROCESS_TIMEOUT_SECONDS}s"
        return build_unhealthy_row(ts, reason), f"m1-health: probe failed ({reason})"
    except (subprocess.SubprocessError, OSError) as exc:
        reason = f"ssh_error: {_short_error(exc)}"
        return build_unhealthy_row(ts, reason), f"m1-health: probe failed ({reason})"

    if proc.returncode != 0:
        raw_err = (proc.stderr or "").strip() or (proc.stdout or "").strip() or f"exit_{proc.returncode}"
        detail = raw_err.splitlines()[0][:120]
        reason = f"ssh_rc_{proc.returncode}: {detail}"
        return build_unhealthy_row(ts, reason), f"m1-health: probe failed ({reason})"

    try:
        metrics = parse_probe_output(proc.stdout)
    except (ValueError, KeyError, TypeError) as exc:
        reason = f"parse_error: {_short_error(exc)}"
        return build_unhealthy_row(ts, reason), f"m1-health: probe failed ({reason})"

    return build_health_row(ts, metrics, admission_load), None


def journal_file_for_ts(journal_dir: Path, ts: float) -> Path:
    """Return events-YYYY-MM.jsonl using UTC month derived from ts."""
    dt = datetime.fromtimestamp(ts, tz=timezone.utc)
    return journal_dir / f"events-{dt.year:04d}-{dt.month:02d}.jsonl"


def append_journal_row(journal_dir: Path, row: Dict[str, Any]) -> Path:
    """Atomically append one JSON line to events-YYYY-MM.jsonl under LOCK_EX."""
    target = journal_file_for_ts(journal_dir, float(row["ts"]))
    target.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(row, separators=(",", ":")) + "\n"
    with open(target, "a", encoding="utf-8") as fh:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        try:
            fh.write(line)
            fh.flush()
            os.fsync(fh.fileno())
        finally:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
    return target


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Emit m1 runner_health row into coordinator journal.")
    parser.add_argument("--host", default=DEFAULT_HOST, help="SSH host alias for M1 (default: m1)")
    parser.add_argument(
        "--admission-load",
        type=float,
        default=None,
        help="Admission load threshold (default: runners.json m1.admission_load or 12.0)",
    )
    parser.add_argument(
        "--journal-dir",
        type=Path,
        default=DEFAULT_JOURNAL_DIR,
        help=f"Coordinator journal directory (default: {DEFAULT_JOURNAL_DIR})",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print the JSON row to stdout without writing to the journal",
    )
    args = parser.parse_args(list(argv) if argv is not None else None)

    adm_load = args.admission_load if args.admission_load is not None else default_admission_load()
    if not math.isfinite(adm_load):
        print("m1-health: --admission-load must be finite", file=sys.stderr)
        return 1

    row, warn = probe_m1(host=args.host, admission_load=adm_load)
    if warn:
        print(warn, file=sys.stderr)

    if args.dry_run:
        print(json.dumps(row))
        return 0

    try:
        append_journal_row(args.journal_dir, row)
    except OSError as exc:
        print(f"m1-health: journal append failed ({_short_error(exc)})", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
