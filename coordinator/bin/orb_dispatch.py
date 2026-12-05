#!/usr/bin/env python3
"""Launch and read one Amp orb job per unit of work, behind ORB_DISPATCH.
The Amp CLI owns every credential: no key is read, written, passed in argv, or logged."""

from __future__ import annotations

from collections import defaultdict
from contextvars import ContextVar
from datetime import datetime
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
FALSY = {"0", "false", "no", "off"}
_OPAQUE_TOKEN = re.compile(r"(?<![A-Za-z0-9/._-])(?=[A-Za-z0-9_-]{24,})(?=[A-Za-z0-9_-]*\d)(?=[A-Za-z0-9_-]*[A-Za-z])[A-Za-z0-9_-]+")
_DIAG_WORDS = frozenset({"error", "fatal", "warning", "model", "limit", "credits", "usage", "quota", "rate", "invalid", "unknown", "unsupported", "failed", "failure", "denied", "unauthorized", "authentication", "timeout", "timed", "connection", "reset", "closed", "broken", "pipe", "unavailable", "overloaded", "orb", "runner", "executor", "thread", "amp", "status", "code", "http", "monthly", "balance", "spend", "need", "least", "start", "resume", "your", "with", "from", "that", "this", "have", "been", "not", "for", "and", "the", "are", "was", "use", "work", "without", "machine", "local", "own", "cli", "option", "flag", "argument", "write", "response", "logged", "api", "key", "too", "many", "requests", "bad", "gateway", "502", "503", "504", "429"})
THREAD_URL = re.compile(r"https://ampcode\.com/threads/(T-[0-9A-Za-z-]+)")
VERDICT_LINE = re.compile(r"(?m)^\s*(?:PROVIDES|CHECK|VERDICT):\s*(?:PASS|FAIL)\b.*$")
RATE_LIMIT = re.compile(r'(?im)^\s*(?:error:\s*)?(?:\{"detail":\s*")?(?:429\s+(?:rate limit|too many requests)|rate limit exceeded|http\s+429\b|status(?:\s+code)?\s*:?\s*429\b)')
QUOTA_REFUSAL = re.compile(
    r"monthly limit|need at least \$\d+ in credits|spend limit|usage limit|quota (?:exhausted|exceeded)|"
    r"insufficient_quota|exceeded your current quota|no credits remaining|credit balance|insufficient balance",
    re.I,
)
DEFINITE_LAUNCH_REFUSAL = re.compile(
    QUOTA_REFUSAL.pattern + r"|"
    r"(?:unknown|unsupported|invalid) model|model [^\n]*not (?:found|available|supported)|"
    r"(?:unknown|invalid) (?:option|flag|argument)|not logged in|authentication (?:failed|required)|"
    r"invalid api key|\bunauthorized\b",
    re.I,
)
BUILD_MODELS = ("google-vertex/gemini-4-neon",)
GATE_MODEL = "openai/gpt-6.2-astra"
PREREAD_MODEL = "google-vertex/gemini-4-neon"
KIMI_TOKENS_PER_MINUTE = 24290
DEFAULT_STATE = Path(os.path.expanduser("~")) / "Code" / "coordinator" / "queue" / "orb-bucket.json"

_AMP_PORT_REPLY = ContextVar("amp_port_reply", default=None)
_LAUNCH_TAG = ContextVar("orb_launch_tag", default=None)

class OrbError(RuntimeError): """A launch or a read that could not be trusted."""
class LaunchRefused(OrbError): pass
class RateLimited(LaunchRefused): """The provider refused for rate: the caller moves on instead of waiting."""
class QuotaRefused(LaunchRefused):
    def __init__(self, message, reset_at=None):
        super().__init__(message)
        self.reset_at = reset_at
class ReadThrottled(OrbError): """Amp throttled repeated exports of this thread."""
class ThreadNotFound(OrbError): """Amp confirmed the thread does not exist."""

def enabled(env=None):
    """Whether orb dispatch is on. Unset means off, so dispatch is unchanged."""
    return ((env if env is not None else os.environ).get("ORB_DISPATCH", "")).strip().lower() in TRUTHY

def launch_recovery_on(env=None):
    return ((env if env is not None else os.environ).get("ORB_LAUNCH_RECOVERY", "")).strip().lower() not in FALSY

def overflow_provider(settings):
    policy = settings.get("placement") if isinstance(settings, dict) else None
    providers = policy.get("providers") if isinstance(policy, dict) else None
    val = providers.get("amp") if isinstance(providers, dict) else None
    return val.strip() if isinstance(val, str) and val.strip() else "amp"

def job_tag(job):
    return f"req:{job[7:19]}" if is_runner_job(job) else None

_LIST_PAGE_SIZE = 50
_LIST_MAX_PAGES = 20

def parse_quota_reset(text, now=None):
    now, msg = time.time() if now is None else float(now), str(text or "")
    if m := re.search(r"resets?\s+(?:at|on)\s+(\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2})?)?)(?:\.\d+)?(?:\s*(Z|[+-]\d{2}:\d{2}|UTC))?", msg, re.I):
        raw, tz = m.group(1), m.group(2)
        if len(raw) == 10: raw, tz = raw + "T00:00:00", tz or "+00:00"
        if tz:
            try:
                ts = datetime.fromisoformat(raw + ("+00:00" if tz.upper() in ("Z", "UTC") else tz)).timestamp()
                if ts > now: return ts
            except (ValueError, OverflowError, OSError):
                pass
    if m := re.search(r"resets at\s+([01]?\d|2[0-3]):([0-5]\d)\s*UTC", msg, re.I):
        reset = now // 86400 * 86400 + int(m.group(1)) * 3600 + int(m.group(2)) * 60
        return reset + 86400 if reset <= now else reset
    if m := re.search(r"requested\s+([1-9]\d{0,8})\s*s\s+retry delay", msg, re.I):
        return now + int(m.group(1))
    return None

def find_thread_by_title(tag, timeout=15):
    if not isinstance(tag, str) or not tag: raise OrbError("thread lookup needs a job tag")
    deadline, seen, offset = time.monotonic() + float(timeout), set(), 0
    for _ in range(_LIST_MAX_PAGES):
        remaining = deadline - time.monotonic()
        if not (remaining > 0): raise OrbError("thread listing timed out")
        args = ["threads", "list", "--include-archived", "--limit", str(_LIST_PAGE_SIZE)]
        if offset: args += ["--offset", str(offset)]
        out = _run(args, timeout=remaining)
        header_seen, sep_seen, empty_seen, page_rows, new_ids = False, False, False, 0, 0
        for line in out.splitlines():
            s = line.strip()
            if not s: continue
            tail = THREAD_URL.fullmatch(s.rsplit(None, 1)[-1])
            if tail:
                if not header_seen or empty_seen: raise OrbError("thread listing unreadable")
                tid = tail.group(1)
                page_rows += 1
                if tid not in seen: seen.add(tid); new_ids += 1
                if s.startswith(tag) and (len(s) == len(tag) or s[len(tag)].isspace()): return tid
                continue
            if not header_seen and not empty_seen and not page_rows and re.fullmatch(r"title\b.*\bthread url", s, re.I):
                header_seen = True; continue
            if header_seen and not sep_seen and not empty_seen and not page_rows and re.fullmatch(r"[─\-\s]+", s):
                sep_seen = True; continue
            if not header_seen and not empty_seen and not page_rows and re.fullmatch(r"no threads(?: found)?\.?", s, re.I):
                empty_seen = True; continue
            raise OrbError("thread listing unreadable")
        if not (header_seen or empty_seen): raise OrbError("thread listing unreadable")
        if offset:
            if page_rows < _LIST_PAGE_SIZE or not new_ids: raise OrbError("thread listing inconclusive after first page")
        elif page_rows < _LIST_PAGE_SIZE:
            return None
        offset += _LIST_PAGE_SIZE
    raise OrbError("thread listing truncated")

def extract_thread_id(result):
    tid = result.get("threadId") if isinstance(result, dict) else None
    if not isinstance(tid, str) or not re.fullmatch(r"T-[0-9A-Za-z-]+", tid):
        raise OrbError("runner job has no registered thread")
    return tid

def format_launch_errors(failures, max_len=196):
    if not failures: return "amp --executor exited 1"
    if len(failures) == 1: return failures[0][1][:max_len].rstrip()
    parsed = [(str(m).rsplit("/", 1)[-1], *msg.partition(": ")[::2]) for m, msg in failures]
    head = parsed[0][1] if len({p for _, p, _ in parsed}) == 1 else "amp launch failed"
    if len({d for _, _, d in parsed}) == 1:
        names = ", ".join(m for m, _, _ in parsed)
        return (f"{head} ({names})" + (f": {parsed[0][2]}" if parsed[0][2] else ""))[:max_len].rstrip()
    budget = max(16, max(32, max_len - len(head) - 2 - 3 * (len(parsed) - 1)) // len(parsed))
    tag_cap = min(12, max(4, budget // 3))
    parts = [f"{m[:tag_cap]}: {(d or p)[:max(8, budget - len(m[:tag_cap]) - 2)]}".rstrip() for m, p, d in parsed]
    return f"{head}: " + " | ".join(parts)

def _safe_stderr(err, args, limit=160, sep="; "):
    text = re.sub(r"\x1b\[[0-9;]*[A-Za-z]", "", str(err or "")).replace("\r", "\n").replace("\x00", "")
    brief = str(args[args.index("-x") + 1]) if "-x" in args and args.index("-x") + 1 < len(args) else ""
    if brief:
        for part in sorted({brief, brief.strip(), *(ln.strip() for ln in brief.splitlines() if ln.strip())}, key=len, reverse=True):
            if part: text = text.replace(part, "")
        for tok in sorted({t for t in re.findall(r"[A-Za-z0-9_./:-]{3,}", brief) if t.lower() not in _DIAG_WORDS}, key=len, reverse=True):
            text = re.sub(r"(?i)(?<![A-Za-z0-9_./:-])" + re.escape(tok) + r"(?![A-Za-z0-9_./:-])", "", text)
    if str(Path(__file__).resolve().parent) not in sys.path: sys.path.insert(0, str(Path(__file__).resolve().parent))
    from coord_logs import redact
    text = _OPAQUE_TOKEN.sub("[redacted]", redact(text))
    lines = [re.sub(r"\s+", " ", ln).strip() for ln in text.splitlines() if ln.strip()]
    if any(re.match(r"^(?:error|fatal):", ln, re.I) for ln in lines): lines = [ln for ln in lines if not re.match(r"^warning:", ln, re.I)]
    return sep.join(lines)[:limit].strip()

def model_for(kind):
    """The model a job kind runs on. A gate never shares the builder's vendor."""
    kind = (kind or "").strip().lower()
    return GATE_MODEL if kind in ("review", "gate") else PREREAD_MODEL if kind.startswith(("preread", "pre-")) else BUILD_MODELS[0]

def _run(args, cwd=None, timeout=300):
    binary = os.environ.get("AMP_BIN") or shutil.which("amp") or ""
    if not binary:
        raise LaunchRefused("the amp CLI is not on PATH; orb dispatch cannot start")
    try:
        done = subprocess.run([binary, *args], cwd=cwd, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise OrbError(f"amp {args[0]} timed out after {timeout}s") from None  # the command holds the brief
    except OSError as exc:
        raise LaunchRefused(f"amp {args[0]} could not run: {type(exc).__name__}") from None
    if done.returncode != 0:  # the exit code only: CLI output may echo the brief or a credential
        err = done.stderr or ""
        if args[:2] == ["threads", "export"]:
            if re.search(r"too many full reads", err, re.I):
                raise ReadThrottled("amp threads export read-throttled")
            tid = re.escape(args[2]) if len(args) > 2 else ""
            if tid and any(re.fullmatch(rf"(?:error:\s*)?thread\s+(?:https://ampcode\.com/threads/)?{tid}\s+(?:does not exist|not found)\.?", line.strip(), re.I) for line in err.splitlines()):
                raise ThreadNotFound("thread not found")
        is_ios_runner = len(args) > 1 and str(args[1]).startswith("runner:")
        no_thread = done.returncode > 0 and args[0] == "--executor" and not THREAD_URL.search((done.stdout or "") + err)
        scrub_lines = _safe_stderr(err, args, limit=2000, sep="\n").splitlines() if args[0] == "--executor" else []
        err_lines = [ln for ln in scrub_lines if re.match(r"^(?:error|fatal):", ln, re.I)]
        diag = "\n".join(err_lines or scrub_lines)
        reset_at = None
        if no_thread and not is_ios_runner and launch_recovery_on() and QUOTA_REFUSAL.search(diag):
            error_type, reset_at = QuotaRefused, parse_quota_reset(diag)
        elif no_thread and RATE_LIMIT.search(diag):
            error_type = RateLimited
        elif no_thread and not is_ios_runner and DEFINITE_LAUNCH_REFUSAL.search(diag):
            error_type = LaunchRefused
        else:
            error_type = OrbError
        detail = "; ".join(scrub_lines)[:160].strip() if args[0] == "--executor" and launch_recovery_on() else ""
        msg = f"amp {args[0]} exited {done.returncode}" + (f": {detail}" if detail else "")
        raise (QuotaRefused(msg, reset_at=reset_at) if error_type is QuotaRefused else error_type(msg))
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
        raise LaunchRefused("a launch needs a brief")
    import journal

    settings = None
    if repo is not None and platform is None:
        try:
            settings = read_settings()["repos"][repo]
            platform = settings.get("platform")
        except (AttributeError, KeyError, OSError, RecursionError, TypeError, ValueError):
            journal.emit("refused", "orb_dispatch", repo=repo, reason="launch_settings_unreadable")
            raise LaunchRefused("cannot read repository launch settings") from None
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
        tag = _LAUNCH_TAG.get()
        extra = ["--title", tag] if isinstance(tag, str) and tag and platform != "ios" else []
        out = _run([*args, *extra, "-x", brief], cwd, timeout)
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
    if reset is None:
        reset = parse_quota_reset(message, now)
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


def read_rows(filename, *, strict=False):
    path = Path(os.environ.get("COORDQ_DIR", os.path.expanduser("~/Code/coordinator/queue")), filename)
    try:
        rows = json.loads(path.read_text())
        if strict and not isinstance(rows, dict):
            raise ValueError("registry must be an object")
        return path, rows if isinstance(rows, dict) else {}
    except (OSError, ValueError, RecursionError) as error:
        if isinstance(error, RecursionError) and not strict:
            raise
        if strict and not isinstance(error, FileNotFoundError):
            raise OrbError("runner registry unreadable") from None
        return path, {}


def native_reply(thread, project): return {"thread": {"threadId": thread, "projectId": project, "status": "running"}}

def amp_launch_reply(job, native, project):
    thread = dict(threadId=job, projectId=project, status="running")
    if (port_reply := _AMP_PORT_REPLY.get()) is not None:
        port_reply["thread"] = thread
        thread = {**thread, "threadId": native}
    return {"thread": thread}


def is_runner_job(handle):
    return isinstance(handle, str) and re.fullmatch(r"runner:[0-9a-f]{64}", handle) is not None


def legacy_amp_thread(handle):
    return str(handle).startswith("T-") or is_runner_job(handle)


_FIRST_RUN_CHECKPOINTS = """
    SELECT run.thread_id, run.requested_at, json_extract(run.payload_json, '$.startedAt'),
           run.completed_at, json_extract(thread.payload_json, '$.worktreePath'),
           json_extract(initial.payload_json, '$.ref'), json_extract(final.payload_json, '$.ref'),
           json_extract(run.payload_json, '$.modelSelection.model')
    FROM json_each(?) AS ids
    JOIN orchestration_v2_projection_runs AS run ON run.thread_id = ids.value AND run.ordinal = 1
    JOIN orchestration_v2_projection_threads AS thread ON thread.thread_id = run.thread_id
    JOIN orchestration_v2_projection_checkpoints AS final
      ON final.checkpoint_id = json_extract(run.payload_json, '$.checkpointId')
     AND final.thread_id = run.thread_id AND final.run_id = run.run_id
     AND final.app_run_ordinal = run.ordinal AND final.status = 'ready'
    JOIN orchestration_v2_projection_checkpoints AS initial
      ON initial.thread_id = run.thread_id AND initial.scope_id = final.scope_id
     AND initial.ordinal_within_scope = 0 AND initial.run_id IS NULL AND initial.status = 'ready'
    WHERE run.status = 'completed'
    ORDER BY run.completed_at DESC
"""


def _checkpoint_rows(threads, deadline):
    try:
        path = Path(os.environ.get("T3_STATE_DB") or "~/.t3/userdata/statev2.sqlite").expanduser().absolute()
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.1)) as db:
            db.set_progress_handler(lambda: int(time.monotonic() >= deadline), 1000)
            return db.execute(_FIRST_RUN_CHECKPOINTS, (json.dumps(list(threads)),)).fetchall()
    except (OSError, RuntimeError, ValueError, sqlite3.Error):
        return []


def checkpoint_heads(path, initial, final, timeout):
    if not isinstance(path, str) or not os.path.isabs(path):
        return None, None
    if not all(isinstance(ref, str) and re.fullmatch(r"refs/t3/orchestration-v2/checkpoints/[A-Za-z0-9_/-]+", ref)
               for ref in (initial, final)):
        return None, None
    try:
        parents = subprocess.check_output(
            ["git", "--no-replace-objects", "-C", path, "show", "-s", "--no-notes", "--format=%P", initial, final, "--"],
            stderr=subprocess.DEVNULL, timeout=timeout,
        ).splitlines()
    except (OSError, ValueError, subprocess.SubprocessError):
        return None, None
    if not 1 <= len(parents) <= 2 or not all(re.fullmatch(rb"(?:[0-9a-f]{40}|[0-9a-f]{64})", head) for head in parents):
        return None, None
    return parents[0].decode(), parents[-1].decode()


def first_run_matches(attempts, deadline, max_seconds):
    if not attempts:
        return
    for thread, requested, started, completed, path, initial, final, model in _checkpoint_rows(attempts, deadline):
        if not all(isinstance(value, str) for value in (requested, started, completed)):
            continue
        try:
            times = [datetime.fromisoformat(value.replace("Z", "+00:00")) for value in (requested, started, completed)]
            if any(stamp.tzinfo is None for stamp in times):
                continue
            request_at, start_at, end_at = (stamp.timestamp() for stamp in times)
        except (ValueError, OverflowError, OSError):
            continue
        if not (request_at <= start_at and 0 < (seconds := end_at - start_at) < max_seconds):
            continue
        matches = [reading for launch, seen, reading in attempts[thread] if 0 < launch <= request_at and end_at <= seen]
        if time.monotonic() >= deadline:
            break
        if len(matches) == 1:
            yield matches[0], path, initial, final, model, seconds


def _run_evidence(attempts, completions, deadline, max_seconds):
    receipts, checkpoints = defaultdict(list), defaultdict(list)
    for row in completions:
        job, head, time_seen = row["data"].get("job_id"), row.get("head"), row.get("ts")
        cost = row["data"].get("cost_usd")
        if (isinstance(job, str) and job and "head" in row and (head is None or isinstance(head, str))
                and row["data"].get("outcome") in ("finished", "completed", "failed", "stopped", "early_end")
                and type(time_seen) in (int, float) and type(cost) in (int, float) and 0 <= cost < float("inf")):
            receipts[job, head].append((time_seen, cost))
    readings = []
    for attempt in attempts:
        launch, seen = attempt["launched_at"], attempt["seen_at"]
        prices = {cost for at, cost in receipts.get(attempt["receipt_key"], ()) if 0 < launch < at <= seen}
        price = prices.pop() if len(prices) == 1 else attempt["cost_usd"]
        evidence = dict(head_before=None, head_after=None, models=[attempt["model"]], seconds=None,
                        cost_usd=price if type(price) in (int, float) and 0 <= price < float("inf") else None,
                        early_candidate=attempt["early_candidate"])
        readings.append(evidence)
        if handle := attempt["handle"]:
            checkpoints[handle].append((launch, seen, evidence))
    matches = sorted(first_run_matches(checkpoints, deadline, float("inf")),
                     key=lambda run: not (run[0]["early_candidate"] and run[-1] < max_seconds))
    for evidence, path, initial, final, model, seconds in matches:
        if (remaining := deadline - time.monotonic()) > 0:
            evidence["head_before"], evidence["head_after"] = checkpoint_heads(path, initial, final, min(remaining, 0.25))
        evidence.update(seconds=seconds, models=[model] if isinstance(model, str) and model else evidence["models"])
    return readings


def worktree_branch(path):
    if not isinstance(path, str) or not path or not os.path.isdir(path):
        return ""
    dotgit = os.path.join(path, ".git")
    try:
        if os.path.isfile(dotgit):
            with open(dotgit, encoding="utf-8", errors="replace") as fh: first = fh.readline().strip()
            if not first.startswith("gitdir:"): return ""
            gd = first[7:].strip()
            head_path = os.path.join(gd if os.path.isabs(gd) else os.path.normpath(os.path.join(path, gd)), "HEAD")
        elif os.path.isdir(dotgit): head_path = os.path.join(dotgit, "HEAD")
        else: return ""
        with open(head_path, encoding="utf-8", errors="replace") as fh: head = fh.readline().strip()
    except OSError: return ""
    return head[16:].strip() if head.startswith("ref: refs/heads/") else ""


def thread_workspace_branch(thread):
    return worktree_branch(thread.get("worktreePath"))


def has_workspace_branch(thread):
    return "worktreePath" in thread or "branch" in thread


def is_root_workspace(thread, run):
    path = thread.get("worktreePath")
    if not path:
        return True
    try:
        listing = run(["git", "-C", path, "rev-parse", "--git-dir", "--git-common-dir"], timeout=60)
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired, OSError):
        return True
    lines = listing.splitlines()
    if len(lines) != 2:
        return True
    return os.path.realpath(os.path.join(path, lines[0])) == os.path.realpath(os.path.join(path, lines[1]))



def lane_fixer_workspace(thread, pr, used, run):
    enabled = live_runner(None) is not None
    if not enabled and is_root_workspace(thread, run):
        return None
    path = thread.get("worktreePath")
    if not isinstance(path, str) or not path or path in used or not (pr or {}).get("headRefOid"):
        return None
    head, branch = pr["headRefOid"], pr["headRefName"]
    if branch.startswith("herdr/"):
        return None
    if enabled:
        if not os.path.isfile(os.path.join(path, ".git")):
            return None
        return reusable_fixer_workspace(thread, head, branch)
    try:
        sha, branch_name = run(["git", "-C", path, "rev-parse", "HEAD", "--abbrev-ref", "HEAD"], timeout=60).splitlines()
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired, OSError, ValueError):
        return None
    if (sha.strip(), branch_name.strip()) != (head, branch):
        return None
    return {"type": "existing_worktree", "worktreePath": path}


def record_fixer_workspace(workspace, used):
    if workspace and workspace["type"] == "existing_worktree":
        used.add(workspace["worktreePath"])


def reusable_fixer_workspace(thread, head, branch):
    path = thread.get("worktreePath")
    if not isinstance(path, str) or not path or "\x00" in path or thread.get("status") not in (
        "completed", "interrupted", "failed"
    ):
        return None
    try:
        git_dir, common_dir, current_head, current_branch = subprocess.check_output(
            ["git", "-C", path, "rev-parse", "--git-dir", "--git-common-dir", "HEAD", "--abbrev-ref", "HEAD"],
            text=True, stderr=subprocess.DEVNULL, timeout=30,
        ).splitlines()
    except (subprocess.SubprocessError, OSError, ValueError):
        return None
    if (current_head, current_branch) != (head, branch):
        return None
    if os.path.realpath(os.path.join(path, git_dir)) == os.path.realpath(os.path.join(path, common_dir)):
        return None
    return {"type": "existing_worktree", "worktreePath": path}


class LiveRunner:
    def __init__(self, transport, status):
        self._call = transport
        self._status = status

    def backend_of(self, job_id, *, native=False):
        if not isinstance(job_id, str) or not job_id:
            return None
        if native or not job_id.startswith(("ticket:", "gate:")):
            return "amp" if legacy_amp_thread(job_id) else None
        try:
            handle = read_rows("dispatch-receipts.json")[1].get(job_id)
        except RecursionError:
            return None
        if not isinstance(handle, str) or not handle:
            return None
        return "amp" if legacy_amp_thread(handle) else "t3"

    def read(self, handle=None, *, status_only=False, timeout=None, attempts=None, completions=(), max_seconds=180, **options):
        if attempts is not None:
            return _run_evidence(attempts, completions, time.monotonic() + (timeout if timeout is not None else 1), max_seconds)
        if status_only:
            return self._status(handle)
        if handle is None:
            return self._call("t3_thread_list", options, timeout=timeout)
        return self._call("t3_thread_read", {"threadId": handle, **options}, timeout=timeout)

    def fixer_workspace(self, handle, head, branch):
        code, raw = self.read(handle, limit=1)
        try:
            report = json.loads(raw) if code == 0 else None
        except (TypeError, ValueError):
            return {}, None
        thread = report.get("thread") if isinstance(report, dict) else None
        if not isinstance(thread, dict):
            return {}, None
        selection = {"instanceId": thread.get("providerInstanceId"), "model": thread.get("model")}
        return selection, reusable_fixer_workspace(thread, head, branch)

    def start(self, job, **options):
        port_reply = {}
        token = _AMP_PORT_REPLY.set(port_reply)
        try:
            code, reply = self._call("t3_thread_launch", job, **options)
        finally:
            _AMP_PORT_REPLY.reset(token)
        if code and isinstance(reply, str):
            try:
                _record_launch_refusal(job, reply)
            except (OSError, ValueError, sqlite3.Error) as exc:
                print(f"runner refusal receipt unavailable ({type(exc).__name__})", file=sys.stderr)
        return code, json.dumps(port_reply) if code == 0 and port_reply else reply

    def send(self, handle=None, message=None, *, request_id=None, timeout=None, prepared=None):
        if prepared is not None:
            return self._call("t3_thread_send", prepared)
        args = {"threadId": handle, "message": message}
        if request_id is None:
            return self._call("t3_thread_send", args)
        args.update(mode="queue", clientRequestId=request_id)
        return self._call("t3_thread_send", args, timeout=timeout)

    def read_for_settlement(self, handle, head):
        if legacy_amp_thread(handle):
            from orb_bridge import read_thread

            return read_thread(handle, head, timeout=10)
        return self.read(handle, limit=1)

    def settle(self, handle):
        return self._call("t3_thread_organize", {"threadId": handle, "action": "settle"})

    def archive_idle_threads(self, handles):
        from orb_bridge import archive_amp_thread

        return archive_amp_thread(handles)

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


def live_runner(transport, *, status=None, require_explicit_flag=False):
    try:
        settings = read_settings()
    except (OSError, ValueError, RecursionError):
        return None
    default = False if require_explicit_flag else enabled()
    if isinstance(settings, dict) and settings.get("RUNNER_PORT", default) is True:
        return LiveRunner(transport, status)
    return None


def amp_thread_detector():
    runner = live_runner(None)
    if runner is None:
        return legacy_amp_thread
    return lambda handle: runner.backend_of(handle, native=True) == "amp"
