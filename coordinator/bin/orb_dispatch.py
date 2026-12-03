#!/usr/bin/env python3
"""Launch and read one Amp orb job per unit of work, behind ORB_DISPATCH.
The Amp CLI owns every credential: no key is read, written, passed in argv, or logged."""

from __future__ import annotations

import fcntl
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
import time
from contextlib import closing

TRUTHY = {"1", "true", "yes", "on"}
THREAD_URL = re.compile(r"https://ampcode\.com/threads/(T-[0-9A-Za-z-]+)")
VERDICT_LINE = re.compile(r"(?m)^\s*(?:PROVIDES|CHECK|VERDICT):\s*(?:PASS|FAIL)\b.*$")
RATE_LIMIT = re.compile(r'(?im)^\s*(?:error:\s*)?(?:\{"detail":\s*")?(?:429\s+(?:rate limit|too many requests)|rate limit exceeded|http\s+429\b|status(?:\s+code)?\s*:?\s*429\b)')
BUILD_MODELS = ("morph/morph-dsv41flash", "morph/morph-dsv41flash-1017")
GATE_MODEL = "openai/gpt-6.2-astra"
PREREAD_MODEL = "morph/morph-kimik31"
KIMI_TOKENS_PER_MINUTE = 24290
DEFAULT_STATE = Path(os.path.expanduser("~")) / "Code" / "coordinator" / "queue" / "orb-bucket.json"

class OrbError(RuntimeError): """A launch or a read that could not be trusted."""
class RateLimited(OrbError): """The provider refused for rate: the caller moves on instead of waiting."""
class ReadThrottled(OrbError): """Amp throttled repeated exports of this thread."""
class ThreadNotFound(OrbError): """Amp confirmed the thread does not exist."""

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
        done = subprocess.run([binary, *args], cwd=cwd, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise OrbError(f"amp {args[0]} timed out after {timeout}s") from None  # the command holds the brief
    except OSError as exc:
        raise OrbError(f"amp {args[0]} could not run: {type(exc).__name__}") from None
    if done.returncode != 0:  # the exit code only: CLI output may echo the brief or a credential
        if args[:2] == ["threads", "export"]:
            err = done.stderr or ""
            if re.search(r"too many full reads", err, re.I):
                raise ReadThrottled("amp threads export read-throttled")
            tid = re.escape(args[2]) if len(args) > 2 else ""
            if tid and any(re.fullmatch(rf"(?:error:\s*)?thread\s+(?:https://ampcode\.com/threads/)?{tid}\s+(?:does not exist|not found)\.?", line.strip(), re.I) for line in err.splitlines()):
                raise ThreadNotFound("thread not found")
        raise OrbError(f"amp {args[0]} exited {done.returncode}")
    return done.stdout

def final_text(export):
    """The last message's text if the assistant sent it with no tool call pending; else "".
    Roles come from `amp threads export` JSON, so no quoted text can pose as a speaker."""
    messages = (export or {}).get("messages") if isinstance(export, dict) else None
    last = messages[-1] if isinstance(messages, list) and messages else {}
    blocks = last.get("content") if isinstance(last, dict) and isinstance(last.get("content"), list) else []
    if last.get("role") != "assistant" or any(isinstance(x, dict) and x.get("type") == "tool_use" for x in blocks):
        return ""
    return "\n".join(x.get("text") or "" for x in blocks if isinstance(x, dict) and x.get("type") == "text").strip()

def launch(brief, model=None, cwd=None, timeout=300, *, repo=None, platform=None, orb_provider=None):
    if not isinstance(brief, str) or not brief.strip():
        raise OrbError("a launch needs a brief")
    import journal

    settings = None
    if repo is not None and platform is None:
        try:
            settings = read_settings()["repos"][repo]
            platform = settings.get("platform")
        except (AttributeError, KeyError, OSError, RecursionError, TypeError, ValueError):
            journal.emit("refused", "orb_dispatch", repo=repo, reason="launch_settings_unreadable")
            raise OrbError("cannot read repository launch settings") from None
    chosen = model or model_for("build")
    args = ["--executor", "orb", "--model", chosen]
    failure_reason = "ios_orb_launch_failed"
    if platform == "ios":
        if settings is not None:
            runner = settings.get("ampRunner")
            directory = settings.get("ampRunnerDir")
            if (runner != "m1" or not isinstance(directory, str) or not directory.isprintable()
                    or not Path(directory).is_absolute() or ".." in Path(directory).parts
                    or Path(directory).name != repo.rsplit("/", 1)[-1]):
                journal.emit("refused", "orb_dispatch", repo=repo, reason="ios_runner_invalid")
                raise OrbError("iOS dispatch needs the M1 runner and an absolute checkout path")
            args = ["--executor", f"runner:{runner}", "--runner-dir", directory, "--model", chosen]
            failure_reason = "ios_runner_launch_failed"
        else:
            if (not isinstance(orb_provider, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]*", orb_provider)
                    or orb_provider.lower() == "builtin" or orb_provider.lower().startswith("aop_")):
                journal.emit("refused", "orb_dispatch", repo=repo, reason="ios_orb_provider_invalid")
                raise OrbError("iOS orb dispatch needs a configured self-hosted provider")
            args += ["--orb-execute", "--orb-provider", orb_provider]
    try:
        out = _run([*args, "-x", brief], cwd, timeout)
        found = THREAD_URL.search(out)
        if not found:
            raise OrbError("no thread URL in the launch output, so the job would be lost")
    except OrbError:
        if platform == "ios":
            journal.emit("refused", "orb_dispatch", repo=repo, reason=failure_reason)
        raise
    return {"threadId": found.group(1), "url": found.group(0), "model": chosen}


def transcript(thread_id, cwd=None, timeout=120):
    """Read one thread through its JSON export: `running`, `done`, or `failed`, plus the text."""
    if not isinstance(thread_id, str) or not thread_id.strip():
        raise OrbError("a transcript needs a thread id")
    try:
        text = final_text(json.loads(_run(["threads", "export", thread_id.strip()], cwd, timeout)))
    except ValueError:
        raise OrbError(f"{thread_id}: the thread export was not JSON") from None
    if not text:
        return {"state": "running", "text": ""}
    limited = RATE_LIMIT.search(text)
    if limited:
        raise RateLimited(f"{thread_id} was rate limited: {limited.group(0)}")
    return {"state": "failed" if re.search(r"(?im)^\s*(?:error|fatal)[:\s]", text) else "done", "text": text}

def verdict(text):
    """The verdict lines of `transcript()["text"]` (the gate's own final message), or nothing."""
    lines = VERDICT_LINE.findall(text or "")
    return {line.split(":", 1)[0].strip().lower(): line.strip() for line in lines[-3:]} if lines else {}


class Bucket:
    """A per-account token bucket; a state file it cannot trust grants nothing."""

    def __init__(self, path=None, per_minute=KIMI_TOKENS_PER_MINUTE, account="kimi"):
        self.per_minute = int(per_minute)
        self.path = Path(path or DEFAULT_STATE.with_name(f"orb-bucket-{account}.json"))

    def take(self, tokens, now=None):
        """Spend `tokens` if the bucket holds them, refilling by the time elapsed."""
        now = time.time() if now is None else float(now)
        try:
            data = json.loads(self.path.read_text())
            raw_held, raw_at = data["tokens"], data["at"]
            if type(raw_held) not in (int, float) or type(raw_at) not in (int, float):
                raise ValueError("token state must be JSON numbers, not booleans or text")
            held, at = float(raw_held), float(raw_at)
            if not (math.isfinite(held) and math.isfinite(at)) or held < 0:
                raise ValueError("token state is not a finite count")
        except FileNotFoundError:
            held, at = float(self.per_minute), now  # a first run is never delayed
        except (OSError, ValueError, KeyError, TypeError, OverflowError):
            print("orb bucket unreadable, granting nothing", file=sys.stderr)
            return False
        held = min(self.per_minute, held + max(0.0, now - at) * (self.per_minute / 60.0))
        if tokens > held:
            return False  # no wait: the caller moves to the next reviewer
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps({"tokens": round(held - tokens, 3), "at": now}))
        except OSError:
            raise OrbError("the token bucket cannot be written") from None
        return True


QUOTA_REFUSAL = re.compile(
    r"spend limit|usage limit|quota (?:exhausted|exceeded)|insufficient_quota|exceeded your current quota|"
    r"no credits remaining|credit balance|insufficient balance", re.I,
)


def _record_launch_refusal(job, reply):
    import journal
    from route import refusal_response

    request = job.get("clientRequestId")
    selection = job.get("modelSelection")
    if not isinstance(selection, dict):
        return
    provider, model = selection.get("instanceId"), selection.get("model")
    if not all(isinstance(value, str) and value for value in (request, provider, model)):
        return
    now = time.time()
    payload, status, reset = refusal_response(reply, now)
    if status and 400 <= status < 500 and status not in (402, 403, 429):
        return
    error = payload.get("error")
    failure = error if isinstance(error, dict) else {"message": error}
    message, code = str(failure.get("message", "")), failure.get("code")
    if code == "insufficient_quota" or QUOTA_REFUSAL.search(message):
        kind = "quota_or_billing"
    elif status == 429 or code == "rate_limit_exceeded" or RATE_LIMIT.search(message):
        kind = "rate_limit"
    else:
        return
    if reset is None and (delay := re.search(r"requested\s+([1-9]\d{0,8})\s*s\s+retry delay", message, re.I)):
        reset = now + int(delay[1])
    if reset is None and (clock := re.search(r"resets at\s+([01]?\d|2[0-3]):([0-5]\d)\s*UTC", message, re.I)):
        reset = now // 86400 * 86400 + int(clock[1]) * 3600 + int(clock[2]) * 60
        if reset <= now:
            reset += 86400
    identity = f"{provider}:{model}"
    fields = journal.parse_request_id(request)
    key = ":".join(request.split(":", 3)[:3]) if fields["kind"] == "gate" else request
    route_key = hashlib.sha256(json.dumps([request, provider, model]).encode()).hexdigest()[:24]
    job_id = f"{key}:refused-{route_key}"
    workspace = job.get("workspaceStrategy")
    base = workspace.get("baseRef") if isinstance(workspace, dict) else None
    head = fields["head"] or (base if isinstance(base, str) and re.fullmatch(r"[0-9a-f]{40}", base) else None)
    directory = Path(journal.journal_dir()).absolute()
    directory.mkdir(parents=True, exist_ok=True)
    with (directory / "runner-refusals.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        spool = directory.with_name(directory.name + ".spool")
        def matches(row):
            return (isinstance(row, dict) and row.get("event") == "job_ended" and row.get("head") == head
                    and isinstance(data := row.get("data"), dict) and data.get("job_id") == job_id
                    and data.get("outcome") == "refused")
        if spool.is_file():
            with closing(sqlite3.connect(spool.as_uri() + "?mode=ro", uri=True, timeout=2)) as db:
                if db.execute("SELECT 1 FROM sqlite_master WHERE name='pending'").fetchone() and any(
                        matches(json.loads(line)) for line, in db.execute("SELECT line FROM pending")):
                    return
        if not any(matches(row) for row in journal.recent_rows()):
            journal.emit("job_ended", "orb_dispatch", repo=fields["repo"], ticket=fields["ticket"], pr=fields["pr"],
                         head=head, model=model, data=dict(job_id=job_id, request=request, outcome="refused",
                                                          kind=kind, provider=identity, reset=reset))


def read_rows(filename):
    path = Path(os.environ.get("COORDQ_DIR", os.path.expanduser("~/Code/coordinator/queue")), filename)
    try:
        rows = json.loads(path.read_text())
        return path, rows if isinstance(rows, dict) else {}
    except (OSError, ValueError, RecursionError):
        return path, {}


def legacy_amp_thread(handle):
    return str(handle).startswith("T-")


class LiveRunner:
    def __init__(self, transport, status):
        self._call = transport
        self._status = status

    def backend_of(self, job_id, *, native=False, projects=None):
        if not isinstance(job_id, str) or not job_id:
            return None
        request = not native and job_id.startswith(("ticket:", "gate:"))
        handle = read_rows("dispatch-receipts.json")[1].get(job_id) if request else job_id
        if not isinstance(handle, str) or not handle:
            return None
        if projects is None:
            projects = read_rows("orb-projects.json")[1]
        entry = projects.get(handle)
        if (isinstance(entry, (dict, str)) and entry) or legacy_amp_thread(handle):
            return "amp"
        return "t3" if request else None

    def read(self, handle=None, *, status_only=False, timeout=None, **options):
        if status_only:
            return self._status(handle)
        if handle is None:
            return self._call("t3_thread_list", options, timeout=timeout)
        return self._call("t3_thread_read", {"threadId": handle, **options}, timeout=timeout)

    def start(self, job, **options):
        code, reply = self._call("t3_thread_launch", job, **options)
        if code and isinstance(reply, str):
            try:
                _record_launch_refusal(job, reply)
            except (OSError, ValueError, sqlite3.Error) as exc:
                print(f"runner refusal receipt unavailable ({type(exc).__name__})", file=sys.stderr)
        return code, reply

    def send(self, handle=None, message=None, *, request_id=None, timeout=None, prepared=None):
        if prepared is not None:
            return self._call("t3_thread_send", prepared)
        args = {"threadId": handle, "message": message}
        if request_id is None:
            return self._call("t3_thread_send", args)
        args.update(mode="queue", clientRequestId=request_id)
        return self._call("t3_thread_send", args, timeout=timeout)

    def stop(self, handle, run, *, queued=False, timeout=None):
        if queued:
            return self._call("t3_queue", dict(threadId=handle, action="cancel", queuedRunId=run), timeout=timeout)
        return self._call("t3_thread_interrupt", {"threadId": handle, "runId": run})


def read_settings():
    override = os.environ.get("COORDQ_TICKETS_CONFIG")
    config = Path(override) if override else Path.home() / ".coordinator/tickets.json"
    if not override and not config.exists():
        config = Path(__file__).resolve().parents[1] / "config/tickets.json"
    return json.loads(config.read_text(encoding="utf-8"))


def live_runner(transport, *, status=None):
    try:
        settings = read_settings()
    except (OSError, ValueError, RecursionError):
        return None
    if isinstance(settings, dict) and settings.get("RUNNER_PORT") is True:
        return LiveRunner(transport, status)
    return None


def amp_thread_detector(projects=None):
    runner = live_runner(None)
    if runner is None:
        return legacy_amp_thread
    return lambda handle: runner.backend_of(handle, native=True, projects=projects) == "amp"
