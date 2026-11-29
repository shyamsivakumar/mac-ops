#!/usr/bin/env python3
"""Launch and read one Amp orb job per unit of work, behind ORB_DISPATCH.

Nothing here runs unless the flag is truthy. The Amp CLI owns every credential,
so no key is read, written, passed on a command line, or logged here.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time

TRUTHY = {"1", "true", "yes", "on"}
THREAD_URL = re.compile(r"https://ampcode\.com/threads/(T-[0-9A-Za-z-]+)")
VERDICT_LINE = re.compile(r"(?m)^\s*(?:PROVIDES|CHECK|VERDICT):\s*(?:PASS|FAIL)\b.*$")
RATE_LIMIT = re.compile(r"(?i)429|rate limit exceeded|24290")
ASSISTANT = re.compile(r"(?m)^##\s+Assistant\b")
BUILD_MODELS = ("morph/morph-dsv41flash", "morph/morph-dsv41flash-1017")
GATE_MODEL = "openai/gpt-6.2-astra"
PREREAD_MODEL = "morph/morph-kimik31"
KIMI_TOKENS_PER_MINUTE = 24290
DEFAULT_STATE = Path(os.path.expanduser("~")) / "Code" / "coordinator" / "queue" / "orb-bucket.json"


class OrbError(RuntimeError):
    """A launch or a read that could not be trusted."""


class RateLimited(OrbError):
    """The provider refused for rate, so the caller moves on instead of waiting."""


def enabled(env=None):
    """Whether orb dispatch is on. Unset means off, so dispatch is unchanged."""
    return ((env if env is not None else os.environ).get("ORB_DISPATCH", "")).strip().lower() in TRUTHY


def model_for(kind):
    """The model a job kind runs on. A gate never shares the builder's vendor."""
    kind = (kind or "").strip().lower()
    return GATE_MODEL if kind in ("review", "gate") else PREREAD_MODEL if kind.startswith(("preread", "pre-")) else BUILD_MODELS[0]


def _run(args, cwd=None, timeout=300):
    binary = os.environ.get("AMP_BIN") or shutil.which("amp") or ""
    if not binary:
        raise OrbError("the amp CLI is not on PATH; orb dispatch cannot start")
    try:
        done = subprocess.run([binary, *args], cwd=cwd, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError) as exc:
        raise OrbError(f"amp {args[0]} could not run: {exc}") from exc
    if done.returncode != 0:
        first = (done.stderr or done.stdout or "").strip().splitlines()[:1]
        raise OrbError(f"amp {args[0]} exited {done.returncode}: {first[0] if first else 'no output'}")
    return done.stdout


def launch(brief, model=None, cwd=None, timeout=300):
    """Start one orb thread and return its id. `amp -x` returns before the work ends,
    so a caller polls `transcript` instead of reading work out of this output."""
    if not isinstance(brief, str) or not brief.strip():
        raise OrbError("a launch needs a brief")
    chosen = model or model_for("build")
    out = _run(["--executor", "orb", "--model", chosen, "-x", brief], cwd, timeout)
    found = THREAD_URL.search(out)
    if not found:
        raise OrbError("no thread URL in the launch output, so the job would be lost")
    return {"threadId": found.group(1), "url": found.group(0), "model": chosen}


def transcript(thread_id, cwd=None, timeout=120):
    """Read one thread as markdown: `running`, `done`, or `failed`, plus the text."""
    if not isinstance(thread_id, str) or not thread_id.strip():
        raise OrbError("a transcript needs a thread id")
    text = _run(["threads", "markdown", thread_id.strip()], cwd, timeout)
    limited = RATE_LIMIT.search(text)
    if limited:
        raise RateLimited(f"{thread_id} was rate limited: {limited.group(0)}")
    if not ASSISTANT.search(text):
        return {"state": "running", "text": text}
    return {"state": "failed" if re.search(r"(?im)^\s*(?:error|fatal)[:\s]", text) else "done", "text": text}


def verdict(text):
    """The provider, check and verdict lines of a finished gate, or nothing."""
    lines = VERDICT_LINE.findall(text or "")
    return {line.split(":", 1)[0].strip().lower(): line.strip() for line in lines[-3:]} if lines else {}


class Bucket:
    """A per-account token bucket, so one shared key is not asked faster than it allows.
    An unreadable or unwritable state file grants nothing: failing closed costs a delay."""

    def __init__(self, path=None, per_minute=KIMI_TOKENS_PER_MINUTE):
        self.path, self.per_minute = Path(path or DEFAULT_STATE), int(per_minute)

    def take(self, tokens, now=None):
        """Spend `tokens` if the bucket holds them, refilling by the time elapsed."""
        now = time.time() if now is None else float(now)
        try:
            data = json.loads(self.path.read_text())
            held, at = float(data["tokens"]), float(data["at"])
        except FileNotFoundError:
            held, at = float(self.per_minute), now  # first run
        except (OSError, ValueError, KeyError, TypeError) as exc:
            print(f"orb bucket unreadable, granting nothing: {type(exc).__name__}", file=sys.stderr)
            return False
        held = min(self.per_minute, held + max(0.0, now - at) * (self.per_minute / 60.0))
        if tokens > held:
            return False
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps({"tokens": round(held - tokens, 3), "at": now}))
        except OSError as exc:
            raise OrbError(f"the token bucket cannot be written: {exc}") from exc
        return True
