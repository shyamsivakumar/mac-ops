#!/usr/bin/env python3
"""Launch and read one Amp orb job per unit of work, behind ORB_DISPATCH.
The Amp CLI owns every credential: no key is read, written, passed in argv, or logged."""

from __future__ import annotations

import os
import re
import shutil
import subprocess

TRUTHY = {"1", "true", "yes", "on"}
THREAD_URL = re.compile(r"https://ampcode\.com/threads/(T-[0-9A-Za-z-]+)")
VERDICT_LINE = re.compile(r"(?m)^\s*(?:PROVIDES|CHECK|VERDICT):\s*(?:PASS|FAIL)\b.*$")
RATE_LIMIT = re.compile(r"(?i)429|rate limit exceeded|24290")
BUILD_MODELS = ("morph/morph-dsv41flash", "morph/morph-dsv41flash-1017")
GATE_MODEL = "openai/gpt-6.2-astra"
PREREAD_MODEL = "morph/morph-kimik31"


class OrbError(RuntimeError):
    """A launch or a read that could not be trusted."""


class RateLimited(OrbError): """The provider refused for rate: the caller moves on instead of waiting."""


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
    except subprocess.TimeoutExpired:
        raise OrbError(f"amp {args[0]} timed out after {timeout}s") from None  # the command holds the brief
    except OSError as exc:
        raise OrbError(f"amp {args[0]} could not run: {type(exc).__name__}") from None
    if done.returncode != 0:  # the exit code only: CLI output may echo the brief or a credential
        raise OrbError(f"amp {args[0]} exited {done.returncode}")
    return done.stdout


def assistant_text(markdown):
    """The final turn's text if the assistant spoke it. Headings inside code fences
    (tool output, quoted examples) are not speaker changes; a later speaker yields ""."""
    speaker, body, fenced = None, [], False
    for line in (markdown or "").splitlines():
        if line.lstrip().startswith("```"):
            fenced = not fenced
        heading = None if fenced else re.match(r"##\s+(\w+)", line)
        speaker, body = (heading.group(1), []) if heading else (speaker, body + [line])
    return "\n".join(body).strip() if speaker == "Assistant" else ""


def launch(brief, model=None, cwd=None, timeout=300):
    """Start one orb thread and return its id; `amp -x` returns before the work ends."""
    if not isinstance(brief, str) or not brief.strip():
        raise OrbError("a launch needs a brief")
    chosen = model or model_for("build")
    out = _run(["--executor", "orb", "--model", chosen, "-x", brief], cwd, timeout)
    found = THREAD_URL.search(out)
    if not found:
        raise OrbError("no thread URL in the launch output, so the job would be lost")
    return {"threadId": found.group(1), "url": found.group(0), "model": chosen}


def transcript(thread_id, cwd=None, timeout=120):
    """Read one thread: `running`, `done`, or `failed`, plus the text."""
    if not isinstance(thread_id, str) or not thread_id.strip():
        raise OrbError("a transcript needs a thread id")
    text = assistant_text(_run(["threads", "markdown", thread_id.strip()], cwd, timeout))
    if not text:
        return {"state": "running", "text": ""}
    limited = RATE_LIMIT.search(text)
    if limited:
        raise RateLimited(f"{thread_id} was rate limited: {limited.group(0)}")
    return {"state": "failed" if re.search(r"(?im)^\s*(?:error|fatal)[:\s]", text) else "done", "text": text}


def verdict(text):
    """The verdict lines of `transcript()["text"]` (the gate's own last turn), or nothing."""
    lines = VERDICT_LINE.findall(text or "")
    return {line.split(":", 1)[0].strip().lower(): line.strip() for line in lines[-3:]} if lines else {}
