#!/usr/bin/env python3
"""Launch and read one Amp orb job per unit of work, behind ORB_DISPATCH.
The Amp CLI owns every credential: no key is read, written, passed in argv, or logged."""

from __future__ import annotations

from collections import defaultdict
from contextvars import ContextVar
from datetime import datetime
import fcntl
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

if __package__: from . import core_runner
else:
    if str(Path(__file__).resolve().parent) not in sys.path: sys.path.insert(0, str(Path(__file__).resolve().parent))
    import core_runner

TRUTHY, FALSY = set(core_runner.TRUTHY_VALUES), set(core_runner.OFF_VALUES)
_OPAQUE_TOKEN = re.compile(r"(?<![A-Za-z0-9/._-])(?=[A-Za-z0-9_-]{24,})(?=[A-Za-z0-9_-]*\d)(?=[A-Za-z0-9_-]*[A-Za-z])[A-Za-z0-9_-]+")
_DIAG_WORDS = frozenset({"error", "fatal", "warning", "model", "limit", "credits", "usage", "quota", "rate", "invalid", "unknown", "unsupported", "failed", "failure", "denied", "unauthorized", "authentication", "timeout", "timed", "connection", "reset", "closed", "broken", "pipe", "unavailable", "overloaded", "orb", "runner", "executor", "thread", "amp", "status", "code", "http", "monthly", "balance", "spend", "need", "least", "start", "resume", "your", "with", "from", "that", "this", "have", "been", "not", "for", "and", "the", "are", "was", "use", "work", "without", "machine", "local", "own", "cli", "option", "flag", "argument", "write", "response", "logged", "api", "key", "too", "many", "requests", "bad", "gateway", "502", "503", "504", "429"})
THREAD_URL = re.compile(r"https://ampcode\.com/threads/(T-[0-9A-Za-z-]+)")
VERDICT_LINE, RATE_LIMIT, QUOTA_REFUSAL, DEFINITE_LAUNCH_REFUSAL = core_runner.VERDICT_LINE_RE, core_runner.RATE_LIMIT_RE, core_runner.QUOTA_REFUSAL_RE, core_runner.DEFINITE_LAUNCH_REFUSAL_RE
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

def enabled(env=None): return core_runner.env_flag_enabled("ORB_DISPATCH", env, default=False)
def launch_recovery_on(env=None): return core_runner.env_flag_enabled("ORB_LAUNCH_RECOVERY", env, default=True)
def overflow_provider(settings): return core_runner.placement_provider(settings, "amp", "amp")
job_tag, parse_quota_reset, final_text = core_runner.job_tag, core_runner.parse_quota_reset, core_runner.final_text
_LIST_PAGE_SIZE = 50
_LIST_MAX_PAGES = 20

def find_thread_by_title(tag, timeout=15):
    if not isinstance(tag, str) or not tag: raise OrbError("thread lookup needs a job tag")
    deadline, seen, offset = time.monotonic() + float(timeout), set(), 0
    for _ in range(_LIST_MAX_PAGES):
        remaining = deadline - time.monotonic()
        if not (remaining > 0): raise OrbError("thread listing timed out")
        args = ["threads", "list", "--include-archived", "--limit", str(_LIST_PAGE_SIZE)]
        if offset: args += ["--offset", str(offset)]
        out = _run(args, timeout=remaining)
        header_seen, empty_seen, page_rows, new_ids = False, False, 0, 0
        for line in out.splitlines():
            s = line.strip()
            if not s: continue
            matches = THREAD_URL.findall(s)
            if matches:
                if not header_seen or empty_seen: raise OrbError("thread listing unreadable")
                tid = matches[-1]
                page_rows += 1
                if tid not in seen: seen.add(tid); new_ids += 1
                if s.startswith(tag) and (len(s) == len(tag) or s[len(tag)].isspace()): return tid
                continue
            if not page_rows and not empty_seen and re.fullmatch(r"title\b.*\bthread url", s, re.I):
                header_seen = True; continue
            if not page_rows and not empty_seen and re.fullmatch(r"[─\-\s]+", s):
                if "───" in s: header_seen = True
                continue
            if not page_rows and re.match(r"^no threads\b", s, re.I):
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

def format_launch_errors(failures, max_len=196): return core_runner.format_launch_errors(failures, max_len, empty_message="amp --executor exited 1", mixed_head="amp launch failed")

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

def model_for(kind): return core_runner.select_kind_model(kind, build_model=BUILD_MODELS[0], gate_model=GATE_MODEL, preread_model=PREREAD_MODEL)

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
            exp = core_runner.classify_export_stderr(err, str(args[2]) if len(args) > 2 else "", url_prefix="https://ampcode.com/threads/")
            if exp == "read_throttled": raise ReadThrottled("amp threads export read-throttled")
            if exp == "not_found": raise ThreadNotFound("thread not found")
        scrub_lines = _safe_stderr(err, args, limit=2000, sep="\n").splitlines() if args[0] == "--executor" else []
        kind, msg, reset_at = core_runner.classify_executor_exit(done.returncode, args, recovery_on=launch_recovery_on(), has_thread_ref=bool(THREAD_URL.search((done.stdout or "") + err)), scrub_lines=scrub_lines, prefix="amp", quota_re=QUOTA_REFUSAL, rate_limit_re=RATE_LIMIT, refusal_re=DEFINITE_LAUNCH_REFUSAL, reset_parser=parse_quota_reset)
        raise QuotaRefused(msg, reset_at=reset_at) if kind == "quota" else {"rate_limit": RateLimited, "launch_refused": LaunchRefused, "error": OrbError}[kind](msg)
    return done.stdout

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
    argv, err_code, mode = core_runner.build_executor_launch_args(brief, chosen, default_executor="orb", platform=platform, repo=repo, runner=settings.get("ampRunner") if settings is not None else None, runner_dir=settings.get("ampRunnerDir") if settings is not None else None, use_runner_settings=settings is not None, provider=orb_provider, provider_flags=("--orb-execute", "--orb-provider"), title_tag=_LAUNCH_TAG.get())
    if err_code:
        reason, text = ("ios_runner_invalid", "iOS dispatch needs the M1 runner and an absolute checkout path") if err_code == "ios_runner_invalid" else ("ios_orb_provider_invalid", "iOS orb dispatch needs a configured self-hosted provider")
        journal.emit("refused", "orb_dispatch", repo=repo, reason=reason)
        raise OrbError(text)
    failure_reason = "ios_runner_launch_failed" if mode == "runner" else "ios_orb_launch_failed"
    try:
        out = _run(argv, cwd, timeout)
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
        export = json.loads(_run(["threads", "export", thread_id.strip()], cwd, timeout))
        text = final_text(export)
    except ValueError:
        raise OrbError(f"{thread_id}: the thread export was not JSON") from None
    if not text and (stale := stale_export(export)):
        # A thread with no final reply that has not moved for STALE_THREAD_SECONDS is over: it never started or it
        # stopped without a final message. Reporting `running` forever held builder slots for days (2026-12-06:
        # JAR#85, TNR#169, AT#714 never started; AT#761 stopped on 12-05) and nothing reaped them.
        return {"state": "failed", "text": f"error: runner thread {stale}; no final reply"}
    status, result, matched = core_runner.classify_transcript_text(text, rate_limit_re=RATE_LIMIT)
    if status == "rate_limited": raise RateLimited(f"{thread_id} was rate limited: {matched}")
    return result

STALE_THREAD_SECONDS = 1800


def stale_export(export, now=None):
    """Why an exported thread with no final reply is over, or None while it may still be working."""
    if not isinstance(export, dict) or not isinstance(export.get("messages"), list):
        return None
    try:
        updated = datetime.fromisoformat(str(export.get("updatedAt")).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None
    idle = (time.time() if now is None else now) - updated
    if idle < STALE_THREAD_SECONDS:
        return None
    replies = sum(1 for m in export["messages"] if isinstance(m, dict) and m.get("role") == "assistant")
    return f"{'never started' if not replies else 'stopped'} (no activity for {int(idle // 60)} min)"


def verdict(text): return core_runner.parse_verdict_lines(text, pattern=VERDICT_LINE)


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

    record = core_runner.build_launch_refusal(job, reply, time.time(), refusal_response, journal.parse_request_id, quota_re=QUOTA_REFUSAL, rate_limit_re=RATE_LIMIT, reset_parser=parse_quota_reset)
    if record is None: return
    head, job_id = record["head"], record["data"]["job_id"]
    directory = Path(journal.journal_dir()).absolute()
    directory.mkdir(parents=True, exist_ok=True)
    with (directory / "runner-refusals.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        spool = directory.with_name(directory.name + ".spool")
        if spool.is_file():
            with closing(sqlite3.connect(spool.as_uri() + "?mode=ro", uri=True, timeout=2)) as db:
                if db.execute("SELECT 1 FROM sqlite_master WHERE name='pending'").fetchone() and any(core_runner.matches_refusal_row(json.loads(line), head, job_id) for line, in db.execute("SELECT line FROM pending")):
                    return
        if not any(core_runner.matches_refusal_row(row, head, job_id) for row in journal.recent_rows()):
            journal.emit("job_ended", "orb_dispatch", **record)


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


is_runner_job = core_runner.is_runner_job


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
