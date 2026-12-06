"""One GitHub call path for every coordinator caller.

The GitHub core quota is 5000 calls an hour for the user, and every caller
in the coordinator shares it. On 2026-11-18 it reached 0 at 12:44 UTC and
the lane driver, the overnight shift and gatekeep all stalled. This module
is the one place a caller's GitHub reads go through, so the count is known
and the repeated reads are served from a cache.

Three things live here.

`api_remaining()` reads the quota. The `rate_limit` endpoint does not count
against the core limit, so the read is cheap; it is still shared per
process, because several callers ask for it in one pass.

`run()` is a `subprocess.run` for a GitHub command. It records the call for
the usage report, and it serves a repeated list read from a short-lived
file cache when the caller's environment turns the cache on.

`cached()`, `store()` and `record()` are the same three steps for the
callers that already own their subprocess call, such as the overnight
shift, which starts the command in its own process group.

The cache is never used for a read that decides a merge or a gate on a
head. A head SHA read (`gh pr view`, `gh api .../pulls/<n>`) is not a
cacheable command here, so a short TTL on a list can never carry a stale
head into a merge decision. The floor is checked by the caller, because a
caller that may skip a read is the one that knows the read is optional.
"""
import argparse
import fcntl
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import uuid
from collections import defaultdict
from contextlib import contextmanager
from contextvars import ContextVar
from functools import lru_cache
from pathlib import Path

from typing import TYPE_CHECKING

_BIN_DIR = str(Path(__file__).resolve().parent)
if _BIN_DIR not in sys.path: sys.path.insert(0, _BIN_DIR)
if TYPE_CHECKING: import core_gh_cli, core_store
elif __package__: from . import core_gh_cli, core_store
else: import core_gh_cli, core_store
import journal
DEFAULT_FLOOR, LIST_TTL, TOKEN_VARS, ApiBudgetExhausted = (
    core_gh_cli.DEFAULT_FLOOR, 120, core_gh_cli.TOKEN_VARS, core_gh_cli.ApiBudgetExhausted)
COLLECTION_ROUTES, IMMUTABLE_TTL, SHA, IMMUTABLE_ROUTES, SINGLE_OBJECT_ROUTES = (
    core_gh_cli.COLLECTION_ROUTES, core_gh_cli.IMMUTABLE_TTL, core_gh_cli.SHA, core_gh_cli.IMMUTABLE_ROUTES, core_gh_cli.SINGLE_OBJECT_ROUTES)
READ_COMMANDS, CREDENTIAL_FLAGS, CACHEABLE_COMMANDS, GROUPS = (
    core_gh_cli.READ_COMMANDS, core_gh_cli.CREDENTIAL_FLAGS, core_gh_cli.CACHEABLE_COMMANDS, core_gh_cli.GROUPS)
SEARCH, CORE, GRAPHQL, REST_GROUPS, REPO_GRAPHQL_VERBS, REPO_REST_VERBS, GRAPHQL_GROUPS = (
    core_gh_cli.SEARCH, core_gh_cli.CORE, core_gh_cli.GRAPHQL, core_gh_cli.REST_GROUPS, core_gh_cli.REPO_GRAPHQL_VERBS, core_gh_cli.REPO_REST_VERBS, core_gh_cli.GRAPHQL_GROUPS)
VALUE_FLAGS, BODY_FLAGS, KNOWN_FLAGS, OUTPUT_FILTER_FLAGS, _HEADER_CANDIDATE, _GITHUB_HEADER = (
    core_gh_cli.VALUE_FLAGS, core_gh_cli.BODY_FLAGS, core_gh_cli.KNOWN_FLAGS, core_gh_cli.OUTPUT_FILTER_FLAGS, core_gh_cli._HEADER_CANDIDATE, core_gh_cli._GITHUB_HEADER)
tokens, significant, has_body, _gh, verb, endpoint, graphql_operation, route = (
    core_gh_cli.tokens, core_gh_cli.significant, core_gh_cli.has_body, core_gh_cli._is_gh, core_gh_cli.verb, core_gh_cli.endpoint, core_gh_cli.graphql_operation, core_gh_cli.route)
unknown_short_flag, method, resource, has_flag, paginated, include_requested, immutable, filtered = (
    core_gh_cli.unknown_short_flag, core_gh_cli.method, core_gh_cli.resource, core_gh_cli.has_flag, core_gh_cli.paginated, core_gh_cli.include_requested, core_gh_cli.immutable, core_gh_cli.filtered)
_split_headers, _status, _last_status, _per_page, _header_blocks, status_lines, strip_headers = (
    core_gh_cli._split_headers, core_gh_cli._status, core_gh_cli._last_status, core_gh_cli._per_page, core_gh_cli._header_blocks, core_gh_cli.status_lines, core_gh_cli.strip_headers)
requests, _failed_request, settle, pages_unknown, classify = (
    core_gh_cli.requests, core_gh_cli._failed_request, core_gh_cli.settle, core_gh_cli.pages_unknown, core_gh_cli.classify)
CACHE_ON = "COORDINATOR_GH_CACHE"
CACHE_DIR = Path(os.environ.get("COORDINATOR_GH_CACHE_DIR",
                                os.path.expanduser("~/.cache/coordinator/gh")))
# The usage report reads this file. One line per call that reached GitHub.
USAGE_LOG = Path(os.environ.get("COORDINATOR_GH_USAGE_LOG",
                                os.path.expanduser("~/Library/Logs/coordinator/gh-usage.jsonl")))
USAGE_LOG_MAX = int(os.environ.get("COORDINATOR_GH_USAGE_MAX", 4 * 1024 * 1024))
_CALLER = None
GATEWAY_MARK = "COORDINATOR_GH_VIA"
# A caller whose tests replace its own `subprocess` name hands the helper a
# getter for the launcher, so every gh call still goes through the one it
# can see. Resolved at call time, never captured at import time.
_RUNNER = None
_ETAG_DIR = None
_REMAINING = {}
_REMAINING_TTL = 30.0
_PRIORITY_READS = ContextVar("gh_priority_reads", default=False)


class GhError(RuntimeError):
    def __init__(self, kind, message):
        super().__init__(message)
        self.kind = kind


def floor():
    """Return the reserve this caller keeps, from the shared default."""
    try:
        return int(os.environ.get("COORDINATOR_GH_FLOOR", DEFAULT_FLOOR))
    except ValueError:
        return DEFAULT_FLOOR


def caller():
    """Return the name the usage report files this caller's calls under."""
    named = _CALLER or os.environ.get("COORDINATOR_CALLER")
    if named:
        return named
    return os.path.basename(sys.argv[0] or "python")


def set_runner(getter):
    """Use the caller's own subprocess launcher, looked up on every call."""
    global _RUNNER
    _RUNNER = getter


def set_etag_dir(getter):
    """Keep the etag entries in the caller's own directory, looked up on every call."""
    global _ETAG_DIR
    _ETAG_DIR = getter


def gateway_env():
    """The environment for a gh child the gateway starts, so the observation
    shim on PATH leaves the call to the gateway's own log line."""
    return {**os.environ, GATEWAY_MARK: "gateway"}


def _launch():
    runner = _RUNNER() if _RUNNER else subprocess.run

    def launch(*args, **kwargs):
        kwargs["env"] = {**(kwargs.get("env") or os.environ), GATEWAY_MARK: "gateway"}
        return runner(*args, **kwargs)
    return launch


def set_caller(name):
    """Name this caller in the usage log. A module a caller imports is not
    its own process, so it names itself rather than the command line."""
    global _CALLER
    _CALLER = name


def cache_enabled():
    return os.environ.get(CACHE_ON, "") in ("1", "on", "true", "yes")


def cacheable(argv):
    return core_gh_cli.cacheable(argv, enabled=cache_enabled, account=lambda: context(argv)[1])


def single_object(argv):
    return core_gh_cli.single_object(argv, enabled=cache_enabled, account=lambda: context(argv)[1])


def conditional(argv):
    return core_gh_cli.conditional(argv, eligible=cacheable(argv) or single_object(argv))


def _etag_path(argv):
    base = Path(_ETAG_DIR()) / "gh-etag" if _ETAG_DIR else CACHE_DIR / "etag"
    return base / _key(argv)


def _read_etag(argv):
    path = _etag_path(argv)
    try:
        state = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    if (isinstance(state, dict) and isinstance(state.get("etag"), str)
            and isinstance(state.get("stdout"), str)):
        return state
    try:
        path.unlink()
    except OSError:
        pass
    return None


def _atomic_write(path, text):
    """Write one file atomically, returning True on success and False on OSError."""
    try:
        core_store.atomic_write_text(path, text)
        return True
    except OSError:
        return False


def _write_etag(argv, etag, stdout):
    _atomic_write(_etag_path(argv),
                  json.dumps({"etag": etag, "stdout": stdout}))


def _one_page(argv, body, etag):
    """Return the slurp-shaped body of a one-page read, or None for a full page.

    A page holding as many rows as it asked for may have a next page, so
    only the caller's full read can answer it."""
    try:
        rows = json.loads(body)
    except ValueError:
        rows = None
    if not isinstance(rows, list) or len(rows) >= _per_page(argv):
        _etag_path(argv).unlink(missing_ok=True)
        return None
    stdout = "[" + body.strip() + "]"
    if etag:
        _write_etag(argv, etag, stdout)
    store(argv, stdout)
    return subprocess.CompletedProcess(argv, 0, stdout, "")


def _conditional_run(argv, timeout, caller_name=None):
    """Run one api GET with If-None-Match; only a 304 answers from the file."""
    state = _read_etag(argv)
    extra = ["--include"]
    if state:
        extra += ["-H", f"If-None-Match: {state['etag']}"]
    command = argv
    if paginated(argv):
        command = [word for word in argv
                   if word.split("=", 1)[0] not in ("--paginate", "--slurp")]
    result = _launch()(command + extra, capture_output=True, text=True, timeout=timeout)
    headers, body = _split_headers(result.stdout or "")
    status = _status(headers)
    if status == 304 and state:
        # The ETag says the body is still good, so the TTL cache is renewed
        # too; without this every identical read of an unchanged list pays a
        # core call once the entry expires.
        store(argv, state["stdout"])
        record(argv, 1, caller_name, free="304")
        return subprocess.CompletedProcess(argv, 0, state["stdout"], "")
    record(argv, 1, caller_name)
    # A 2xx is not a success by itself: `gh` can fail locally after a good
    # response, as a `--jq` evaluation error does. Only a command that
    # exited zero may write either cache, or the next identical read would
    # be answered with a cached error and exit zero.
    if result.returncode == 0 and status is not None and 200 <= status < 300:
        header = re.search(r"(?im)^etag:\s*(\S+)\s*$", headers)
        if paginated(argv):
            return _one_page(argv, body, header.group(1) if header else "")
        if header:
            _write_etag(argv, header.group(1), body)
        # Keep the body for the short TTL as well. A response with no ETag
        # would otherwise make the next identical read a fresh core call.
        store(argv, body)
    return subprocess.CompletedProcess(argv, result.returncode, body, result.stderr)


def _login_context():
    host = os.environ.get("GH_HOST") or "github.com"
    return [host, _hosts_account(host), _token_id(), os.environ.get("GH_CONFIG_DIR") or ""]


def cached_login(directory, read):
    """Keep the authenticated login for one day per current credential context."""
    login_file = Path(directory) / "gh-login.json"
    try:
        login_file.parent.mkdir(parents=True, exist_ok=True)
        lock = login_file.with_suffix(".lock").open("a")
    except OSError:
        return read()
    with lock:
        try:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        except OSError:
            return read()
        return _cached_login(login_file, read)


def _cached_login(login_file, read):
    identity = _login_context()
    _, account, token, _ = identity
    if not (account or token):
        return read()
    try:
        source = login_file if login_file.exists() else login_file.with_suffix("")
        with source.open(encoding="utf-8") as handle:
            saved = handle.read().strip()
            age = time.time() - os.fstat(handle.fileno()).st_mtime
        if not 0 <= age < 86400:
            saved = ""
        if source == login_file:
            entry = json.loads(saved) if saved else None
        else:
            entry = {"identity": identity, "login": saved} if saved and saved == account and not token else None
    except (OSError, ValueError):
        entry = None
    login = entry.get("login") if isinstance(entry, dict) and entry.get("identity") == identity else None
    hit = isinstance(login, str) and bool(login.strip())
    if not hit:
        login = read()
    if _login_context() != identity:
        raise GhError("auth", "GitHub account changed while reading the login")
    if not hit and isinstance(login, str) and login.strip():
        _atomic_write(login_file, json.dumps({"identity": identity, "login": login}))
    return login


def _hosts_account(host):
    """Return the account `gh` is signed in as for one host, or "".

    The answer is read from gh's own hosts file, so no GitHub call is made.
    A name that cannot be read is an unknown context, and an unknown
    context is never cached: two accounts must not share an entry."""
    config = os.environ.get("GH_CONFIG_DIR") or os.path.join(os.path.expanduser("~"), ".config", "gh")
    try:
        lines = open(os.path.join(config, "hosts.yml")).read().splitlines()
    except OSError:
        return ""
    current = ""
    # Only the host-level field counts: `hosts.yml` keeps a `users:` map
    # beneath the host, and its entries are indented deeper. Reading the
    # first `user:` anywhere would answer with an inactive account.
    candidates = []
    for line in lines:
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if not line[0].isspace():
            current = line.split(":", 1)[0].strip()
            continue
        if current != host:
            continue
        indent = len(line) - len(line.lstrip())
        key, _, value = line.strip().partition(":")
        if key.strip() == "user" and value.strip():
            candidates.append((indent, value.strip()))
    if not candidates:
        return ""
    shallowest = min(indent for indent, _value in candidates)
    names = {value for indent, value in candidates if indent == shallowest}
    # More than one host-level name is ambiguous, so no account is claimed.
    return names.pop() if len(names) == 1 else ""


def _token_id():
    return core_gh_cli._token_id(os.environ)


def argv_host(argv):
    return core_gh_cli.argv_host(argv, default_repo=os.environ.get("GH_REPO") or "")


def context(argv=None):
    """Return (host, identity, checkout, repo_override, token_id) for a call.

    `gh pr list` resolves its repository from the working directory and its
    account from a credential variable or gh's hosts file, so two identical
    commands under different overrides are different reads. A command that
    names a host with `--hostname` is answered by that host's account, not
    the default one. A credential is kept as a fingerprint of every
    variable that is set, never as a value."""
    host = argv_host(argv) or os.environ.get("GH_HOST") or "github.com"
    account = os.environ.get("COORDINATOR_GH_ACCOUNT") or _hosts_account(host)
    repo_override = os.environ.get("GH_REPO") or ""
    return host, account, os.getcwd(), repo_override, _token_id()


def _key(argv):
    import hashlib
    # The key follows the command's own host, so a `--hostname` read is
    # keyed by that host's account and cannot answer another account's read.
    host, account, checkout, repo_override, token_id = context(argv)
    parts = [host, account, checkout, repo_override, token_id] + [str(word) for word in argv]
    return hashlib.sha256("\0".join(parts).encode()).hexdigest()


def cached(argv, *, allow_stale=False):
    """Return a fresh cached stdout for this read, or None when it must run."""
    if not cacheable(argv):
        return None
    path = CACHE_DIR / _key(argv)
    try:
        entry = json.loads(path.read_text())
        if not allow_stale and float(entry["expiry"]) < time.time():
            return None
        return entry["stdout"]
    except (OSError, ValueError, KeyError, TypeError):
        return None


def store(argv, stdout):
    """Keep one read's output for the rest of its TTL."""
    if not cacheable(argv) or not isinstance(stdout, str):
        return
    _atomic_write(CACHE_DIR / _key(argv),
                  json.dumps({"expiry": time.time() + (IMMUTABLE_TTL if immutable(argv) else LIST_TTL),
                            "stdout": stdout}))


def prepare(argv):
    """Return (command to run, headers_counted) for one read."""
    return list(argv), False


def record(argv, count=1, caller_name=None, via=None, free=None):
    """Write one usage-log line per GitHub core request the command made.

    A 304 or a cache hit is passed with `free` and is logged as one row of
    `cost` 0, so the report can tell paid calls from free ones. The quota
    the request spends is on the row, so the report never counts a search
    or a GraphQL read as a core call."""
    if not _gh(argv) or count <= 0:
        return
    if via == "shim":
        pid = os.environ.get("COORDINATOR_GH_PARENT_PID", "")
        parent_pid = int(pid) if re.fullmatch(r"[1-9][0-9]{0,9}", pid) else None
        command = os.environ.get("COORDINATOR_GH_PARENT_COMMAND") or caller_name or "unknown"
    else:
        parent_pid = os.getpid()
        command = os.path.basename(sys.argv[0]) if sys.argv[0] and not sys.argv[0].startswith("-") else "python"
    try:
        cwd = os.getcwd()
    except OSError:
        cwd = None
    row = {"ts": round(time.time(), 3), "caller": caller_name or caller(),
           "resource": resource(argv), "verb": verb(argv),
           "route": route(argv), "call": uuid.uuid4().hex[:12],
           "pid": parent_pid, "parent_command": command, "cwd": cwd}
    if free:
        row["cost"] = 0
        row["cache"] = free
    if via:
        row["via"] = via
    if pages_unknown(argv):
        row["pages"] = "unknown"
    line = json.dumps(row)
    lines = (line + "\n") * count
    # The size check, the rotation and the append are one critical section
    # under a lock. Without it two callers can both see a full log: the
    # first rotates it, and the second replaces `.1` with the new, nearly
    # empty log, destroying the retained history the report reads.
    lock_path = USAGE_LOG.with_suffix(USAGE_LOG.suffix + ".lock")
    try:
        USAGE_LOG.parent.mkdir(parents=True, exist_ok=True)
        with open(lock_path, "a") as lock:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
            try:
                if USAGE_LOG.exists() and USAGE_LOG.stat().st_size > USAGE_LOG_MAX:
                    os.replace(USAGE_LOG, USAGE_LOG.with_suffix(USAGE_LOG.suffix + ".1"))
                with open(USAGE_LOG, "a") as handle:
                    handle.write(lines)
            finally:
                fcntl.flock(lock.fileno(), fcntl.LOCK_UN)
    except OSError:
        return


def quota_key(host=None):
    return core_gh_cli.quota_key(host, env=os.environ, account_lookup=_hosts_account, token_id=_token_id)


def api_remaining(timeout=60, host=None):
    """Return the remaining core and graphql calls for one host, or raise."""
    now = time.time()
    key = quota_key(host)
    entry = _REMAINING.get(key) if key else None
    if entry and entry["at"] and now - entry["at"] < _REMAINING_TTL:
        return dict(entry["value"])
    try:
        probe = ["gh", "api", "rate_limit"]
        if host:
            # The reserve belongs to the host the request targets.
            probe += ["--hostname", host]
        result = _launch()(probe, capture_output=True,
                           text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ApiBudgetExhausted("quota could not be read") from exc
    if result.returncode:
        raise ApiBudgetExhausted("quota could not be read")
    try:
        resources = json.loads(result.stdout)["resources"]
        value = {name: int(resources[name]["remaining"]) for name in ("core", "graphql")}
    except (ValueError, KeyError, TypeError) as exc:
        raise ApiBudgetExhausted("quota response is invalid") from exc
    if key:
        _REMAINING[key] = {"at": now, "value": value}
    return dict(value)


def remaining_or_none(timeout=60, host=None):
    return core_gh_cli.remaining_or_none(api_remaining, timeout=timeout, host=host)


def require_budget(limit=None):
    """Raise when the quota is below the caller's floor."""
    limit = floor() if limit is None else limit
    remaining = api_remaining()
    if min(remaining.values()) < limit:
        raise ApiBudgetExhausted(
            f"optional reads stopped: remaining={remaining}, floor={limit}")
    return remaining


def guard_floor(limit=None, timeout=60, host=None):
    return core_gh_cli.guard_floor(limit, reader=lambda: remaining_or_none(timeout=timeout, host=host), default_floor=floor, priority_active=bool(_PRIORITY_READS.get()))


def below_floor(limit=None, *, remaining=None):
    return core_gh_cli.below_floor(limit, remaining=remaining, reader=remaining_or_none, default_floor=floor)


@lru_cache(maxsize=2)
def _merge_scores(now, log, journal_rows, _journal_dir):
    rows = journal_rows(now)
    lines = []
    for path in (log.with_suffix(log.suffix + ".1"), log):
        try:
            lines.extend(path.read_text(encoding="utf-8", errors="replace").splitlines())
        except FileNotFoundError:
            continue
    return core_gh_cli.merge_scores(now, rows, lines)


def priority(call, *, journal_rows=None, caller_name=None, now=None):
    """Count distinct merged heads with this call type in the 30s before a gate or merge."""
    if journal_rows is None:
        journal_rows = journal.recent_rows
    at = int(time.time() // 60) * 60 if now is None else now
    try:
        scores = _merge_scores(at, USAGE_LOG, journal_rows, os.environ.get("COORD_JOURNAL_DIR"))
    except (OSError, UnicodeError):
        return 0
    return core_gh_cli.priority(call, scores, caller_name=caller_name or caller())


@contextmanager
def priority_reads():
    token = _PRIORITY_READS.set(True)
    try:
        yield
    finally:
        _PRIORITY_READS.reset(token)


def run(argv, timeout=60, stdin=None, limit=None, fresh=False, caller_name=None):
    """Run one GitHub command, from the cache when it is a repeated read.

    The result is a `CompletedProcess`, so a caller keeps its own error
    handling: this function does not decide whether a failed read is a
    refusal or a skip. A `fresh` read is never answered from the short-TTL
    cache, so a caller that must see what GitHub has now is never given an
    old list; its own answer refreshes the entry for everyone else."""
    # A cache hit answers without reading the quota, so a stalled quota
    # probe cannot delay a read that is already paid for.
    if not fresh:
        hit = cached(argv)
        if hit is not None:
            record(argv, 1, caller_name, free="hit")
            return subprocess.CompletedProcess(argv, 0, hit, "")
    started = time.monotonic()
    if limit is not None:
        # The probe and the read share one deadline: the probe gets half of
        # it, and the read gets whatever is left.
        guard_floor(limit, timeout=max(1, int(timeout) // 2),
                    host=argv_host(argv) or None)
        timeout = max(1, int(timeout - (time.monotonic() - started)))
    if stdin is None and conditional(argv):
        answered = _conditional_run(argv, timeout, caller_name)
        if answered is not None:
            return answered
    command, headers_counted = prepare(argv) if stdin is None else (list(argv), False)
    result = _launch()(command, input=stdin, capture_output=True, text=True,
                       timeout=timeout)
    # A caller's launcher need not be a real CompletedProcess, so every part
    # is read with a default.
    stdout = getattr(result, "stdout", "") or ""
    body, count = settle(argv, stdout, headers_counted,
                         failed=getattr(result, "returncode", 0) != 0)
    record(argv, count, caller_name)
    if result.returncode == 0:
        store(argv, body)
    return subprocess.CompletedProcess(argv, result.returncode, body,
                                       getattr(result, "stderr", "") or "")


def run_text(args, *, timeout, stdin=None, optional=False, fresh=False):
    command = ["gh", *args]
    try:
        result = run(command, timeout=timeout, stdin=stdin, fresh=fresh,
                     limit=floor() if optional else None)
    except ApiBudgetExhausted as exc:
        raise GhError("budget", f"the shared floor stopped this optional read: {exc}") from exc
    except subprocess.TimeoutExpired as exc:
        raise GhError("offline", f"gh {' '.join(command[1:3])} timed out after {timeout}s") from exc
    except OSError as exc:
        raise GhError("offline", str(exc)) from exc
    if result.returncode != 0:
        raise GhError(classify(result.stderr), result.stderr.strip() or f"gh exited {result.returncode}")
    return result.stdout


def decode_json(output):
    try:
        return json.loads(output)
    except json.JSONDecodeError as exc:
        raise GhError("error", f"gh returned invalid JSON: {exc}") from exc


def read_json(args, *, timeout, optional=False, fresh=False):
    return decode_json(run_text(args, timeout=timeout, optional=optional, fresh=fresh))


def push_branch(workspace, branch):
    if not isinstance(branch, str) or not branch or branch.startswith("-") or branch in {"main", "master"}:
        raise ValueError("a non-protected branch name is required")
    ref = f"refs/heads/{branch}"
    workspace = Path(workspace).resolve(strict=True)
    git = ["git", "-C", str(workspace)]
    options = dict(capture_output=True, text=True, timeout=30, check=True)
    root = subprocess.run([*git, "rev-parse", "--show-toplevel"], **options).stdout.rstrip("\n")
    if Path(root).resolve() != workspace:
        raise ValueError("workspace must be the worktree root")
    subprocess.run([*git, "check-ref-format", ref], **options)
    origin = subprocess.run([*git, "remote", "get-url", "--push", "--all", "origin"], **options).stdout.strip()
    if not re.fullmatch(r"(?:https://github\.com/|git@github\.com:)shyamsivakumar/[\w.-]+", origin, re.ASCII):
        raise ValueError("origin must have one push URL for a personal repository")
    default = subprocess.run([*git, "symbolic-ref", "--quiet", "refs/remotes/origin/HEAD"], **options).stdout.strip()
    if not default.startswith("refs/remotes/origin/") or default == f"refs/remotes/origin/{branch}":
        raise ValueError("cannot push to the default branch")
    head = subprocess.run([*git, "rev-parse", "--verify", "HEAD^{commit}"], **options).stdout.strip()
    if not re.fullmatch(r"[0-9a-f]{40}", head):
        raise ValueError("a full workspace head is required")
    subprocess.run([*git, "-c", "remote.origin.mirror=false", "push", "--no-follow-tags",
                    "--recurse-submodules=no", "origin", f"{head}:{ref}"], **{**options, "timeout": 60})
    return head


def merge_pinned(repo, pr, head, report, *, dry_run=False):
    if (not isinstance(repo, str) or not re.fullmatch(r"shyamsivakumar/[A-Za-z0-9_.-]+", repo)
            or type(pr) is not int or pr < 1
            or not isinstance(head, str) or not re.fullmatch(r"[0-9a-f]{40}", head) or not isinstance(report, str)):
        return None
    plain = re.sub(r"[*`_]", "", report).rstrip()
    markers = re.findall(r"(?m)^[ \t]*((?:CHECK|PROVIDES|VERDICT):[^\n]*)", plain)
    if (plain.rpartition("\n")[2] != "VERDICT: PASS"
            or {line.rstrip() for line in markers} != {f"CHECK: PASS {head}", f"PROVIDES: PASS {head}", "VERDICT: PASS"}):
        return None
    if dry_run:
        return "would merge"
    result = run(["gh", "api", "--method", "PUT", f"repos/{repo}/pulls/{pr}/merge",
                  "-f", f"sha={head}", "-f", "merge_method=squash"], timeout=40)
    merged = decode_json(result.stdout) if result.returncode == 0 else None
    sha = merged.get("sha") if isinstance(merged, dict) and merged.get("merged") is True else None
    return f"merged {sha}" if isinstance(sha, str) and re.fullmatch(r"[0-9a-f]{40}", sha) else "refused: merge unconfirmed"


def revert_merge(repo, sha, *, signal=None, before=None, after=None, observed_head=None):
    if repo != "shyamsivakumar/mac-ops" or not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{40}", sha):
        return False
    branch = f"auto-revert-{sha}"
    ref = f"refs/heads/{branch}"

    def gh(*args):
        result = run(["gh", *args], timeout=30, fresh=True, caller_name="merge_watch")
        if result.returncode:
            raise RuntimeError(f"gh {' '.join(args[:2])} exited {result.returncode}")
        return result.stdout.strip()

    def receive(number):
        fields = "number,state,baseRefName,headRefName,headRefOid,isCrossRepository,mergeCommit"
        pr = json.loads(gh("pr", "view", str(number), "-R", repo, "--json", fields))
        if (pr["number"] != number or pr["baseRefName"] != "main" or pr["headRefName"] != branch
                or pr["isCrossRepository"] is not False or pr["state"] not in ("OPEN", "MERGED")):
            raise RuntimeError("revert pull request identity changed")
        return pr

    try:
        if any(row.get("event") == "auto_revert" and row.get("repo") == repo and row["data"].get("merge") == sha
               for row in journal.recent_rows() if isinstance(row, dict) and isinstance(row.get("data"), dict)):
            return True
        installer = Path(journal.installation_receipt()["checkout"]) / "install_coordinator.py"
        if not installer.is_absolute() or not installer.is_file():
            raise RuntimeError("canonical installer unavailable")
        pulls = json.loads(gh("api", f"repos/{repo}/commits/{sha}/pulls"))
        matches = [pr["number"] for pr in pulls if pr["merge_commit_sha"] == sha
                   and pr["merged_at"] and pr["base"]["ref"] == "main"]
        if len(matches) != 1 or type(matches[0]) is not int or matches[0] < 1:
            raise RuntimeError("no unique pull request merged at that SHA")
        existing = json.loads(gh("pr", "list", "-R", repo, "--state", "all", "--head", branch, "--json", "number"))
        if not isinstance(existing, list) or len(existing) > 1:
            raise RuntimeError("ambiguous revert pull request")
        number = existing[0]["number"] if existing else None
        if existing and (type(number) is not int or number < 1):
            raise RuntimeError("invalid revert pull request number")
        pr = receive(number) if number else None
        with tempfile.TemporaryDirectory(prefix="mac-ops-revert-") as checkout:
            def git(*args):
                return subprocess.check_output(["git", *args], cwd=checkout, stderr=subprocess.PIPE,
                                               timeout=60).removesuffix(b"\n")

            def reverted_tree(base_commit):
                tree = git("merge-tree", "--write-tree", "--no-messages", "--merge-base", sha, base_commit, f"{sha}^1")
                if tree == git("rev-parse", f"{base_commit}^{{tree}}"):
                    raise RuntimeError("target has no changes to revert on this base")
                return tree

            git("clone", "--quiet", "--no-tags", "--single-branch", "--branch", "main",
                f"https://github.com/{repo}.git", ".")
            base = git("rev-parse", "HEAD").decode("ascii")
            if sha.encode() not in git("rev-list", "--first-parent", base).splitlines():
                raise RuntimeError("target is outside main's first-parent history")
            if not pr or pr["state"] == "OPEN":
                if observed_head is not None and observed_head != base:
                    raise RuntimeError("main moved since the regression was observed")
                expected = reverted_tree(base)
                pushed = bool(git("ls-remote", "--refs", "origin", ref))
                if pushed:
                    git("fetch", "--no-tags", "origin", ref)
                    head = git("rev-parse", "FETCH_HEAD").decode("ascii")
                elif pr:
                    raise RuntimeError("revert branch is missing")
                else:
                    parents = git("show", "-s", "--format=%P", sha).split()
                    git("revert", "--no-edit", *(["-m", "1"] if len(parents) > 1 else []), sha)
                    head = git("rev-parse", "HEAD").decode("ascii")
                if git("merge-tree", "--write-tree", "--no-messages", base, head) != expected:
                    raise RuntimeError("proposed tree differs from the expected inverse")
                if not pushed:
                    git("-c", "remote.origin.mirror=false", "push", "--no-follow-tags", "--recurse-submodules=no",
                        "origin", f"{head}:{ref}")
                if not number:
                    url = gh("pr", "create", "-R", repo, "--base", "main", "--head", branch,
                             "--title", f"Revert #{matches[0]}", "--body", f"Reverts {sha}.")
                    match = re.fullmatch(rf"https://github\.com/{re.escape(repo)}/pull/([1-9][0-9]*)", url)
                    if not match:
                        raise RuntimeError("revert pull request URL unreadable")
                    number = int(match[1])
                pr = receive(number)
                if pr["headRefOid"] != head:
                    raise RuntimeError("revert pull request head moved")
                if pr["state"] == "OPEN":
                    live_ref = git("ls-remote", "--refs", "origin", "refs/heads/main").split()
                    if live_ref != [base.encode(), b"refs/heads/main"]:
                        raise RuntimeError("main moved after checking the proposed inverse")
                    gh("pr", "merge", str(number), "-R", repo, "--squash", "--match-head-commit", head)
                    pr = receive(number)
            landed = (pr["mergeCommit"] or {}).get("oid", "")
            if pr["state"] != "MERGED" or not re.fullmatch(r"[0-9a-f]{40}", landed):
                raise RuntimeError("revert merge unconfirmed")
            git("fetch", "--no-tags", "origin", "refs/heads/main")
            if (landed.encode() not in git("rev-list", "--first-parent", "FETCH_HEAD").splitlines()
                    or git("rev-parse", f"{landed}^{{tree}}") != reverted_tree(f"{landed}^1")):
                raise RuntimeError("landed pull request is not the exact inverse on main")
        subprocess.run([sys.executable, "-I", str(installer), "install"], cwd=installer.parent,
                       capture_output=True, timeout=300, check=True)
        journal.installation_receipt.cache_clear()
        receipt = journal.emit("auto_revert", "merge_watch", repo=repo, pr=number, merge=sha,
                               signal=signal, before=before, after=after, revert=landed)
        if receipt is None or receipt.get("spooled"):
            raise RuntimeError("auto_revert journal write unconfirmed")
        return True
    except (OSError, subprocess.SubprocessError, RuntimeError, AttributeError, KeyError, TypeError, ValueError) as exc:
        reason = str(exc) if type(exc) is RuntimeError else type(exc).__name__
        print(f"merge_watch: revert {sha} incomplete: {reason}", file=sys.stderr)
        return False

def below_floor_report(remaining, *, now=None):
    low = {resource: quota for resource, quota in (remaining or {}).items() if quota < floor()}
    if not low:
        return ""
    now = time.time() if now is None else now
    counts = {resource: defaultdict(int) for resource in low}
    unavailable = []
    for path in (USAGE_LOG.with_suffix(USAGE_LOG.suffix + ".1"), USAGE_LOG):
        try:
            with path.open(encoding="utf-8", errors="replace") as stream:
                for line in stream:
                    try:
                        row = json.loads(line)
                    except ValueError:
                        continue
                    if not isinstance(row, dict) or row.get("cost") == 0:
                        continue
                    resource, ts, name = (row.get(k) for k in ("resource", "ts", "caller"))
                    if (isinstance(resource, str) and resource in counts and type(ts) in (int, float)
                            and now - 3600 <= ts <= now and isinstance(name, str) and name):
                        counts[resource][name] += 1
        except FileNotFoundError:
            continue
        except OSError:
            unavailable.append(path.name)
    report = {resource: {"remaining": quota,
                         "paid_calls": sorted(counts[resource].items(), key=lambda pair: (-pair[1], pair[0]))[:3]}
              for resource, quota in low.items()}
    if unavailable:
        report["unreadable_logs"] = unavailable
    return "GitHub callers below the API floor " + json.dumps(report)


def usage_rows(hours, now=None, by="caller"):
    """Count paid calls per hour and caller (or per route) over the last `hours` hours.

    A call is one invocation: `record` writes one row per page, so rows
    sharing a `call` id are one call. A row from before the id existed is
    its own call. A row of cost 0 is a 304 or a cache hit: it is counted
    apart as free and never as a call."""
    since = (now or time.time()) - hours * 3600
    table = {}
    for number, path in enumerate((USAGE_LOG.with_suffix(USAGE_LOG.suffix + ".1"), USAGE_LOG)):
        if not path.exists():
            continue
        for index, line in enumerate(path.read_text().splitlines()):
            row = json.loads(line)
            if row["ts"] < since:
                continue
            hour = time.strftime("%Y-%m-%d %H:00", time.localtime(row["ts"]))
            key = (hour, row["caller"]) if by == "caller" else (row.get("route") or "unknown",)
            cell = table.setdefault(key, {"calls": {}, "pages": 0, "free": 0})
            if row.get("cost") == 0:
                cell["free"] += 1
                continue
            call = row.get("call") or f"{number}:{index}"
            cell["calls"][call] = (row["resource"] if row["resource"] in ("core", "graphql") else "other", row.get("via") == "shim")
            cell["pages"] += 1
    if by == "route":
        return sorted(table.items(), key=lambda item: -len(item[1]["calls"]))
    return sorted(table.items())


def usage_report(hours, by="caller"):
    if by == "route":
        lines = [f"{'route':<56} {'paid':>6} {'free':>6}"]
        for (name,), cell in usage_rows(hours, by=by):
            lines.append(f"{name:<56} {len(cell['calls']):>6} {cell['free']:>6}")
        return "\n".join(lines)
    header = f"{'hour':<17} {'caller':<24} {'core':>6} {'graphql':>8} {'other':>6} {'pages':>6} {'free':>6} {'via shim (bypassed the gateway)':>32}"
    lines = [header]
    for (hour, name), cell in usage_rows(hours):
        kinds = [kind for kind, _shim in cell["calls"].values()]
        shim = sum(shim for _kind, shim in cell["calls"].values())
        lines.append(f"{hour:<17} {name:<24} {kinds.count('core'):>6} {kinds.count('graphql'):>8} {kinds.count('other'):>6} {cell['pages']:>6} {cell['free']:>6} {shim:>32}")
    return "\n".join(lines)


if __name__ == "__main__":
    if sys.argv[1:2] == ["log-shim"]:
        record(["gh", *sys.argv[3:]], caller_name=sys.argv[2] or "unknown", via="shim")
        sys.exit(0)
    parser = argparse.ArgumentParser(description="GitHub call usage")
    parser.add_argument("command", choices=["usage"])
    parser.add_argument("--hours", type=float, default=24)
    parser.add_argument("--by", choices=["caller", "route"], default="caller")
    args = parser.parse_args()
    print(usage_report(args.hours, args.by))
