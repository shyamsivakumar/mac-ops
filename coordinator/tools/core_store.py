from __future__ import annotations

import calendar
from collections import defaultdict
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager, suppress
from dataclasses import dataclass
import datetime as dt
import fcntl
import glob
from graphlib import CycleError, TopologicalSorter
import hashlib
from itertools import chain
import json
import math
import os
from pathlib import Path
import re
import shutil
import stat
import tempfile
import time
from typing import Any, cast

_QUEUE_FILE = "queue.json"


class Unreadable(ValueError, RuntimeError):
    """Raised or returned when queue state cannot be read or fails validation."""


@dataclass(frozen=True)
class Queue:
    directory: Path
    data: dict[str, Any]

    @property
    def items(self) -> list[dict[str, Any]]:
        return cast(list[dict[str, Any]], self.data["items"])

    @property
    def gated_heads(self) -> dict[str, Any]:
        return cast(dict[str, Any], self.data.get("gatedHeads") or {})

    def gated_head(self, request_id: str) -> int | None:
        entry = self.gated_heads.get(request_id)
        return cast("int | None", entry.get("id") if isinstance(entry, dict) else entry)

    def item_for(self, request_id: str) -> dict[str, Any] | None:
        return next((item for item in self.items if item.get("args", {}).get("clientRequestId") == request_id), None)

    def queued_ids(self) -> set[int]:
        return {int(item["id"]) for item in self.items}


@contextmanager
def file_lock(path: str | Path, *, exclusive: bool = True, blocking: bool = True, mode: int = 0o644) -> Iterator[None]:
    lock_path = Path(path)
    if exclusive:
        lock_path.parent.mkdir(parents=True, exist_ok=True)
    flags = (os.O_CREAT | os.O_RDWR) if exclusive else (os.O_RDONLY if lock_path.is_dir() else os.O_CREAT | os.O_RDONLY)
    fd, locked = os.open(lock_path, flags, mode), False
    try:
        fcntl.flock(fd, (fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH) | (0 if blocking else fcntl.LOCK_NB))
        locked = True
        yield
    finally:
        try:
            if locked:
                fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def atomic_write_text(path: str | Path, text: str, *, mode: int | None = None) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    if mode is None:
        with suppress(FileNotFoundError):
            mode = stat.S_IMODE(target.stat().st_mode)
    fd, raw_tmp = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=target.parent)
    tmp, closed = Path(raw_tmp), False
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            closed = True
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        if mode is not None:
            os.chmod(tmp, mode)
        os.replace(tmp, target)
    except BaseException:
        if not closed:
            os.close(fd)
        with suppress(OSError):
            tmp.unlink()
        raise

def atomic_write_json(path: str | Path, payload: Any, *, indent: int | None = 1, sort_keys: bool = False, mode: int | None = None) -> None:
    atomic_write_text(path, json.dumps(payload, indent=indent, sort_keys=sort_keys), mode=mode)

def load_queue(directory: str | Path) -> Queue | Unreadable:
    root = Path(directory)
    try:
        data = json.loads((root / _QUEUE_FILE).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return Queue(root, {"items": []})
    except (OSError, ValueError) as exc:
        return Unreadable(f"cannot read {_QUEUE_FILE} ({type(exc).__name__})")
    if not isinstance(data, dict) or not isinstance(data.get("items"), list):
        return Unreadable(f"{_QUEUE_FILE} has no valid items list")
    if any(not isinstance(it, dict) or type(it.get("id")) is not int or not isinstance(it.get("args", {}), dict)
           for it in data["items"]):
        return Unreadable(f"{_QUEUE_FILE} has an invalid item")
    heads = data.get("gatedHeads")
    if heads is not None and (not isinstance(heads, dict) or any(
            type(rec.get("id") if isinstance(rec, dict) else rec) not in (int, type(None)) for rec in heads.values())):
        return Unreadable(f"{_QUEUE_FILE} has an invalid gatedHeads map")
    return Queue(root, data)

def load_queue_for_dispatch(directory: str | Path, stop_dispatch: Callable[[str], None]) -> dict[str, Any]:
    primary = Path(directory) / _QUEUE_FILE
    if not primary.exists():
        return {"next": 1, "items": []}
    try:
        return cast(dict[str, Any], json.loads(primary.read_text(encoding="utf-8")))
    except json.JSONDecodeError:
        previous = primary.with_suffix(".json.prev")
        if previous.exists():
            stop_dispatch(f"{_QUEUE_FILE} is not valid JSON, read {_QUEUE_FILE}.prev")
            return cast(dict[str, Any], json.loads(previous.read_text(encoding="utf-8")))
        stop_dispatch(f"{_QUEUE_FILE} invalid and no {_QUEUE_FILE}.prev")
        return {"next": 1, "items": []}

def save_queue(queue: Queue) -> None:
    primary = queue.directory / _QUEUE_FILE
    if primary.exists() and not (queue.directory / "dispatch.stopped").exists():
        shutil.copyfile(primary, primary.with_suffix(".json.prev"))
    atomic_write_json(primary, queue.data)

def tickets_config_path(module_file: str | Path = __file__) -> Path:
    if override := os.environ.get("COORDQ_TICKETS_CONFIG"):
        return Path(override)
    local = Path.home() / ".coordinator" / "tickets.json"
    if local.is_symlink() or local.exists():
        return local
    return Path(module_file).resolve().parents[1] / "config" / "tickets.json"

def load_tickets_config(module_file: str | Path = __file__) -> dict[str, Any]:
    source = tickets_config_path(module_file)
    config = json.loads(source.read_text(encoding="utf-8"))
    if not isinstance(config, dict):
        raise ValueError(f"{source} must contain a JSON object")
    return config


PR_REF_WORDS: tuple[str, ...] = (
    "refs", "ref", "fixes", "fix", "fixed", "closes", "close", "closed",
    "resolves", "resolve", "resolved",
)
PR_REF_WORD: re.Pattern[str] = re.compile(r"(?i)\b(?:" + "|".join(PR_REF_WORDS) + r")\b")
PR_REF_NUMBER: re.Pattern[str] = re.compile(r"(?:([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+))?#(\d+)")
# A reference verb names the numbers in reference position: the list opens
# right after the verb, and the numbers in it are separated by a comma, `and`
# or `&`, or by nothing but spaces. A verb inside prose names nothing, so
# `a defect fix. It belongs with the gallery ticket (#82)` is not a reference
# to #82.
PR_REF_OPEN: re.Pattern[str] = re.compile(r"^[ \t]*:?[ \t]*$")
PR_REF_SEPARATOR: re.Pattern[str] = re.compile(r"^[ \t]*(?:,[ \t]*(?:(?:and|&)[ \t]*)?|(?:and|&)[ \t]*)?$")
FENCED_BLOCK: re.Pattern[str] = re.compile(r"(?s)```.*?```")


def same_repo(named: str | None, repo: str | None) -> bool:
    """True when two `owner/name` names point at the same repository."""
    if not named or not repo:
        return False
    return named.lower().split("/")[-2:] == repo.lower().split("/")[-2:]


def reference_numbers(line: str, start: int) -> list[tuple[str | None, int]]:
    """The numbers a reference verb ending at `start` names, in order.

    The first number must follow the verb directly, and each later number
    must follow a list separator, so a verb inside prose names nothing.
    """
    numbers: list[tuple[str | None, int]] = []
    position, gap_pattern = start, PR_REF_OPEN
    for token in PR_REF_NUMBER.finditer(line, start):
        if not gap_pattern.match(line[position:token.start()]):
            break
        numbers.append((token.group(1), int(token.group(2))))
        position, gap_pattern = token.end(), PR_REF_SEPARATOR
    return numbers


def line_references(line: str, quoted: bool = False) -> Iterator[tuple[str | None, int]]:
    """The (named_repo, number) pairs a line's reference verbs name, in order.

    A verb inside a qualified reference is part of the repository name, not a
    verb: `Refs other/fix#12` names #12 in `other/fix` only. With `quoted`, a
    verb that follows a quote or a backtick is quoted text, not a reference.
    """
    qualified = [token.span() for token in PR_REF_NUMBER.finditer(line)]
    for match in PR_REF_WORD.finditer(line):
        if any(start <= match.start() < end for start, end in qualified):
            continue
        if quoted and match.start() and line[match.start() - 1] in "'\"`":
            continue
        yield from reference_numbers(line, match.end())


def references_issue(body: str | None, number: int, repo: str | None = None) -> bool:
    """True when the body references issue `number` with a reference keyword.

    The keyword carries the numbers that follow it in reference position, so
    `Refs #160, #161` names both, and `owner/name#160` names the issue only
    when the repository is the one in play. A verb inside prose names
    nothing: `a defect fix. It belongs with the gallery ticket (#82)` is not
    a reference to #82.
    """
    for line in (body or "").splitlines():
        for named_repo, token_number in line_references(line):
            if token_number != number:
                continue
            if named_repo and repo and not same_repo(named_repo, repo):
                continue
            return True
    return False


def pr_ticket_refs(title: str | None, body: str | None, repo: str | None = None) -> list[str]:
    """The issue numbers a pull request's title and body reference, in order.

    Fenced blocks and inline code spans are not references, and neither is a
    verb in quoted text. A qualified reference counts only for the repository
    in play, so `other/name#12` is skipped when `repo` is given.
    """
    text = (title or "") + "\n" + (body or "")
    text = FENCED_BLOCK.sub(" ", text)
    text = re.sub(r"`[^`\n]*`", " ", text)
    refs: list[str] = []
    for line in text.splitlines():
        for named_repo, token_number in line_references(line, quoted=True):
            if named_repo and (repo is None or not same_repo(named_repo, repo)):
                continue
            number = str(token_number)
            if number not in refs:
                refs.append(number)
    return refs


MUTE_SECONDS: int = 4 * 60 * 60
VOLATILE: re.Pattern[str] = re.compile(r"\d+ min \(limit \d+\)|running \d+ min")
VOLATILE_TICKS: re.Pattern[str] = re.compile(r"\d+ ticks")

def alarm_stamp(now: dt.datetime | None = None) -> str:
    return (now or dt.datetime.now(dt.timezone.utc)).strftime("%Y-%m-%dT%H:%M:%SZ")

def alarm_moment(text: Any) -> float | None:
    if not isinstance(text, str) or not text:
        return None
    try:
        parsed = dt.datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        return None
    return parsed.replace(tzinfo=dt.timezone.utc).timestamp()

def cause_of(text: Any) -> str:
    return VOLATILE_TICKS.sub("<ticks>", VOLATILE.sub("<time>", str(text or "")).strip())

def key_of(alarm_id: Any, cause: Any) -> str:
    return f"{alarm_id}|{cause_of(cause)}"

def alarm_causes(entry: Any) -> set[str]:
    text = cause_of(entry.get("cause") or entry.get("title")) if isinstance(entry, dict) else ""
    return {part.strip() for part in text.split(";") if part.strip()}

def acked_at(record: Mapping[str, Any]) -> float:
    return alarm_moment(record.get("acked")) or 0

def merge_mute_state(current: Mapping[str, Any], state: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    merged: dict[str, dict[str, Any]] = {}
    for key in set(current) | set(state):
        raw_mine, raw_theirs = state.get(key), current.get(key)
        mine: dict[str, Any] = raw_mine if isinstance(raw_mine, dict) else {}
        theirs: dict[str, Any] = raw_theirs if isinstance(raw_theirs, dict) else {}
        if not mine:
            record = dict(theirs)
        elif not theirs:
            record = dict(mine)
        else:
            record = dict(mine)
            if acked_at(theirs) > acked_at(mine):
                record["acked"] = theirs.get("acked")
                record["until"] = theirs.get("until")
        if not record.get("acked") and not record.get("raised"):
            continue
        merged[key] = record
    return merged

def mute_entry(state: Any, key: str) -> dict[str, Any]:
    value = state.get(key) if isinstance(state, dict) else None
    return value if isinstance(value, dict) else {}

def mute_until(state: Any, key: str) -> float | None:
    return alarm_moment(mute_entry(state, key).get("until"))

def alarm_muted(state: Any, key: str, now: dt.datetime | None = None) -> bool:
    stop = mute_until(state, key)
    return stop is not None and (now or dt.datetime.now(dt.timezone.utc)).timestamp() < stop

def acknowledge_alarm(state: dict[str, Any], key: str, now: dt.datetime | None = None) -> dict[str, Any]:
    current = now or dt.datetime.now(dt.timezone.utc)
    record = dict(mute_entry(state, key))
    record["acked"] = alarm_stamp(current)
    record["until"] = alarm_stamp(current + dt.timedelta(seconds=MUTE_SECONDS))
    state[key] = record
    return record

def mark_alarm_raised(
    state: dict[str, Any], alarm_id: Any, cause: Any, now: dt.datetime | None = None
) -> dict[str, Any]:
    current = now or dt.datetime.now(dt.timezone.utc)
    key = key_of(alarm_id, cause)
    paged = mute_entry(state, key).get("paged")
    record: dict[str, Any] = {"cause": cause_of(cause), "raised": alarm_stamp(current), **({"paged": paged} if paged else {})}
    state[key] = record
    return record

def clear_alarm_raised(state: dict[str, Any] | None, alarm_id: Any) -> None:
    prefix = f"{alarm_id}|"
    for key in list(state or {}):
        if not key.startswith(prefix):
            continue
        record = state[key] if state is not None else None
        if not isinstance(record, dict):
            continue
        record.pop("raised", None)
        record.pop("paged", None)

def decide_alarm(state: Any, alarm_id: Any, cause: Any, now: dt.datetime | None = None) -> str:
    current = now or dt.datetime.now(dt.timezone.utc)
    record = mute_entry(state, key_of(alarm_id, cause))
    if record.get("acked"):
        stop = alarm_moment(record.get("until"))
        if stop is not None and current.timestamp() < stop:
            return "quiet"
    return "raise"

def alarm_is_paged(state: Mapping[str, Any], alarm_id: Any, cause: Any) -> bool:
    paged = [r for k, r in state.items() if k.startswith(f"{alarm_id}|") and isinstance(r, dict) and r.get("paged")]
    if not paged or alarm_id != "factory-watchdog":
        return bool(paged)
    return not (alarm_causes({"cause": cause}) - set().union(*(alarm_causes(r) for r in paged)))


PROMOTION_DAYS, HOLDBACK_PERCENT, SETTLE_DAYS = 14, 20, 7
_REQ_REPO = r"(?P<repo>[^#:\s]+)#(?P<n>\d+)"
_REQ_HEAD = r"(?P<head>[0-9a-f]{40})"
_REQ_TICKET: re.Pattern[str] = re.compile(rf"^ticket:{_REQ_REPO}:a(?P<attempt>\d+)$")
_REQ_HEADED: re.Pattern[str] = re.compile(rf"^(?P<kind>gate|fix|continue):{_REQ_REPO}:{_REQ_HEAD}(?::(?P<rest>.+))?$")
_REQ_ATTEMPT: re.Pattern[str] = re.compile(r"^(?P<work>.+):a(?P<attempt>\d+)$")
_REQ_WORK_REF: re.Pattern[str] = re.compile(_REQ_REPO)
_JOB_REPO = r"[\w-]+/[\w.-]+#[1-9]\d*"
JOB_KEY: re.Pattern[str] = re.compile(
    rf"(?:ticket:{_JOB_REPO}:a[1-9]\d*|gate:{_JOB_REPO}:(?P<head>[0-9a-f]{{40}}))(?::(?P<runner>[a-z0-9-]+))?", re.ASCII
)

def experiment_factors(entry: Mapping[str, Any]) -> list[Any]:
    names = entry.get("names")
    return list(names) if isinstance(names, list) else [entry["name"]]

def valid_experiments(entries: Any) -> tuple[list[dict[str, Any]], list[str]]:
    kept: dict[str, dict[str, Any]] = {}
    notes: list[str] = []
    for entry in entries if isinstance(entries, list) else []:
        ok = (isinstance(entry, dict) and isinstance(entry.get("name"), str)
              and entry.get("side") in ("builder", "gate")
              and isinstance(entry.get("split"), (int, float)) and not isinstance(entry["split"], bool))
        if not ok:
            notes.append(f"experiment skipped, needs a name, a side of builder or gate and a numeric split: {entry!r}")
            continue
        factors = experiment_factors(entry)
        if len(factors) > 1:
            listed = ", ".join(str(factor) for factor in factors)
            notes.append(f"experiment {entry['name']} refused, it turns on {len(factors)} factors ({listed}); split it into one run per factor")
            continue
        if entry["side"] in kept:
            notes.append(f"experiment {entry['name']} refused, {kept[entry['side']]['name']} is already active on side {entry['side']}")
            continue
        kept[entry["side"]] = entry
    builder, gate = kept.get("builder"), kept.get("gate")
    if builder and gate:
        together: list[Any] = []
        for factor in experiment_factors(builder) + experiment_factors(gate):
            if factor not in together:
                together.append(factor)
        if len(together) > 1:
            listed = ", ".join(str(factor) for factor in together)
            kept.pop("gate")
            notes.append(f"experiment {gate['name']} refused, {builder['name']} and {gate['name']} turn on {len(together)} factors ({listed}); one factor per run")
    return list(kept.values()), notes

def has_promotion(entry: Any) -> bool:
    return (isinstance(entry, dict) and entry.get("state") == "promoted"
            and isinstance(entry.get("promoted_at"), (int, float)) and not isinstance(entry["promoted_at"], bool))

def promotion_open(entry: Any, now: float) -> bool:
    return bool(has_promotion(entry) and now < entry["promoted_at"] + PROMOTION_DAYS * 86400)

def experiment_bucket(salt: str, cluster_root: str) -> int:
    return int(hashlib.sha256((salt + cluster_root).encode()).hexdigest(), 16) % 100

def resolve_arm(cluster_root: str, experiment: Mapping[str, Any] | None, state: Mapping[str, Any] | None, now: float) -> str:
    if not experiment:
        return "control"
    name = str(experiment["name"])
    entry = (state or {}).get(name)
    if isinstance(entry, dict) and entry.get("state") == "undone":
        return "control"
    if has_promotion(entry):
        held_back = promotion_open(entry, now) and experiment_bucket("holdback:" + name, cluster_root) < HOLDBACK_PERCENT
        return "control" if held_back else "treatment"
    return "treatment" if experiment_bucket(name, cluster_root) < float(experiment["split"]) else "control"

def parse_request_id(cid: Any) -> dict[str, Any]:
    text = str(cid or "")
    out: dict[str, Any] = {"repo": None, "ticket": None, "pr": None, "head": None, "attempt": None, "kind": "other", "data": {}}
    if m := _REQ_TICKET.match(text):
        return {**out, "kind": "build", "repo": m["repo"], "ticket": int(m["n"]), "attempt": int(m["attempt"])}
    if m := _REQ_HEADED.match(text):
        data = {"suffix": m["rest"]} if m["rest"] else {}
        return {**out, "kind": m["kind"], "repo": m["repo"], "head": m["head"], "pr": int(m["n"]), "data": data}
    if m := _REQ_ATTEMPT.match(text):
        ref = _REQ_WORK_REF.search(m["work"])
        return {**out, **({"repo": ref["repo"], "ticket": int(ref["n"])} if ref else {}),
                "attempt": int(m["attempt"]), "kind": "build", "data": {"request": text}}
    return {**out, "data": {"request": text}} if text else out


MERGED_EVENTS: frozenset[str] = frozenset(("merged", "merged_outside_lane", "partial_merged"))
TERMINAL_STATUSES: frozenset[str] = frozenset(("completed", "interrupted", "failed", "cancelled", "rolled_back", "archived"))
CLAIM_OWNER_PR: re.Pattern[str] = re.compile(r"^(?:check|fix|continue|prereview-fix|review|prereview|vote):([^#:\s]+)#(\d+)(?::|\s|$)")
_CLAIM_ACTIONS: frozenset[str] = frozenset(("acquire", "handover", "stuck", "release"))
_GLOB_TAIL: re.Pattern[str] = re.compile(r"[^/]*[*?].*", flags=re.DOTALL)

def claim_owner_pr(owner: Any, repo: str) -> int | None:
    m = CLAIM_OWNER_PR.match(owner) if isinstance(owner, str) else None
    return int(m[2]) if m and m[1].lower() == repo else None

def claim_stale_reason(
    row: Mapping[str, Any], acq_seq: Mapping[str, int], th_seq: Mapping[str, int],
    merged_seq: Mapping[tuple[str, int], int], ended_threads: Mapping[str, int],
) -> str | None:
    repo, data = row["repo"], row["data"]
    cid, acq = data["claim_id"], acq_seq.get(data["claim_id"], -1)
    pr = data.get("pr") if type(data.get("pr")) is int else claim_owner_pr(data["owner"], repo)
    if merged_seq.get((repo, row["ticket"]), -1) > acq or (pr is not None and merged_seq.get((repo, pr), -1) > acq):
        return "pr_merged"
    thread = data.get("thread")
    if isinstance(thread, str) and thread and not data["owner"].lower().startswith("ticket:") and ended_threads.get(thread, -1) > th_seq.get(cid, acq):
        return "thread_completed"
    return None

def valid_claim_row(row: Any) -> bool:
    if not isinstance(row, Mapping):
        return False
    repo, ticket, d = row.get("repo"), row.get("ticket"), row.get("data")
    if not isinstance(repo, str) or type(ticket) is not int or not isinstance(d, Mapping):
        return False
    expires = d.get("expires_at")
    return (isinstance(d.get("claim_id"), str) and d.get("action") in _CLAIM_ACTIONS
            and isinstance(d.get("owner"), str) and isinstance(d.get("files"), list)
            and all(isinstance(p, str) for p in d["files"])
            and isinstance(expires, (int, float)) and not isinstance(expires, bool) and 0 < expires < float("inf")
            and ("hint" not in d or (isinstance(d["hint"], str) and isinstance(d.get("reason"), str))))

def unreleased_claims(rows: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    items = list(rows)
    latest_by_id = {r["data"]["claim_id"]: r for r in items}
    current_ids = {(r["repo"], r["ticket"]): r["data"]["claim_id"] for r in items if r["data"]["action"] == "acquire"}
    return [row for claim_id in current_ids.values()
            if (row := latest_by_id[claim_id])["data"]["action"] != "release"
            and not (row["data"]["action"] == "stuck" and "hint" in row["data"])]

def claim_matches(path: str, scope: str) -> bool:
    return scope == "." or path == scope or path.startswith(scope.rstrip("/") + "/")

def claim_entry(entry: str) -> tuple[str, frozenset[str]]:
    """`path` claims the whole file; `path::f1,f2` claims only those functions of it."""
    path, _, names = entry.partition("::")
    return path, frozenset(n.strip() for n in names.split(",") if n.strip())

def claim_overlap(a: str, b: str) -> bool:
    (pa, fa), (pb, fb) = claim_entry(a), claim_entry(b)
    return (claim_matches(pa, pb) or claim_matches(pb, pa)) and (not fa or not fb or bool(fa & fb))

def narrow_claim_entries(entries: Iterable[str]) -> set[str]:
    """A file named both whole and by function (scope prose plus a `file::fn` line) is claimed by function."""
    items = set(entries)
    narrow = {claim_entry(e)[0] for e in items if claim_entry(e)[1]}
    return {e for e in items if claim_entry(e)[1] or e not in narrow}

def claim_scope_paths(files: Any) -> set[str]:
    if not isinstance(files, (list, tuple, set)) or any(
        not isinstance(p, str) or p.startswith("/") or "\0" in p or ".." in p.split("/")
        or os.path.normpath(p) == "." for p in files
    ):
        raise ValueError("files must be paths relative to the repository")
    normalized: set[str] = set()
    for path in files:
        base, funcs = claim_entry(path)
        clean = os.path.normpath(_GLOB_TAIL.sub("", base))
        normalized.add(clean + (("::" + ",".join(sorted(funcs))) if funcs else ""))
    return narrow_claim_entries(normalized)

def find_claim_conflict(
    held_rows: Iterable[dict[str, Any]], repo: str, ticket: int, paths: Iterable[str]
) -> tuple[str, dict[str, Any]] | None:
    wanted = tuple(paths)
    for row in held_rows:
        if row["repo"] != repo or row["ticket"] == ticket:
            continue
        for held in row["data"]["files"]:
            if any(claim_overlap(path, held) for path in wanted):
                return held, row
    return None


_Node = tuple[str, int]
_Edge = tuple[_Node, _Node]
_Nodes = Mapping[_Node, Mapping[str, Any]]

def build_wait_graph(claims: Iterable[tuple[Any, Any]], cells: Iterable[tuple[Any, Any]], blocked_by: Iterable[tuple[Any, Any]], stacks: Iterable[tuple[Any, Any]]) -> dict[str, Any]:
    """Build a v1 graph from four iterables of (waiting ticket, blocker) edges."""
    return {"version": 1, "edges": set(chain(claims, cells, blocked_by, stacks))}

def wait_graph_cycles(graph: Mapping[str, Any]) -> Iterator[tuple[Any, ...]]:
    edges: dict[Any, set[Any]] = defaultdict(set)
    reverse: dict[Any, set[Any]] = defaultdict(set)
    for waiter, holder in sorted(graph["edges"]):
        edges[waiter].add(holder)
        reverse[holder].add(waiter)

    def reachable(start: Any, links: Mapping[Any, set[Any]]) -> set[Any]:
        seen: set[Any] = set()
        pending: set[Any] = {start}
        while pending:
            node = pending.pop()
            seen.add(node)
            pending.update(links.get(node, set()) - seen)
        return seen
    while edges:
        try:
            TopologicalSorter(edges).prepare()
            return
        except CycleError as exc:
            start = exc.args[1][0]
        group = reachable(start, edges) & reachable(start, reverse)
        yield tuple(sorted(group))
        edges = {node: targets - group for node, targets in edges.items() if node not in group}

def wait_blocked_edges(ticket: Mapping[str, Any], config: Mapping[str, Any], issues: _Nodes) -> Iterator[_Edge]:
    keys: dict[tuple[str, str], _Node] = {(node[0], match[0]): node for node, issue in issues.items() if (match := ticket["TITLE_KEY"].match(issue["title"]))}
    for (repo, number), issue in issues.items():
        body, *_ = ticket["blocker_sections"](config, issue["body"] or "", (ticket["SECTION_NAME"],)) or [""]
        if not body or body.splitlines()[0].strip().lower().rstrip(".:") in ("none", "n/a", "nil", "-"):
            continue
        qualified, bare = ticket["REPO_REF"], ticket["BARE_REF"]
        local = qualified.sub(" ", body)
        targets: list[_Node | None] = [(m[1].lower(), int(m[2])) for m in qualified.finditer(body)]
        targets.extend((repo, int(m[1])) for m in bare.finditer(local))
        if key := config["repos"][repo].get("key"):
            targets.extend(keys.get((repo, word)) for word in re.findall(rf"\b{re.escape(key)}-\d+\b", local))
        yield from (((repo, number), target) for target in targets if target is not None and target in issues)

def wait_stack_edges(repo: str, pulls: Iterable[Mapping[str, Any]], held: _Nodes, rows: Iterable[Mapping[str, Any]]) -> Iterator[_Edge]:
    refs: dict[int, tuple[_Node, str]] = {}
    branches: dict[str, set[_Node]] = defaultdict(set)
    for pr in pulls:
        numbers = pr_ticket_refs(pr["title"], pr["body"], repo)
        if len(numbers) == 1 and same_repo((pr["head"]["repo"] or {}).get("full_name"), repo):
            node = repo, int(numbers[0])
            refs[pr["number"]] = node, pr["base"]["ref"]
            branches[pr["head"]["ref"]].add(node)
    for node, base in refs.values():
        if base != "main" and len(parents := branches[base]) == 1 and node not in parents:
            yield node, next(iter(parents))
    for row in rows:
        if (isinstance(num := row.get("ticket"), int) and row["event"] == "stack_prepared"
                and (node := (str(row.get("repo")).lower(), num)) in held and node[0] == repo
                and all(child != node for child, _ in refs.values()) and held[node]["data"]["owner"].lower() == f"ticket:{repo}#{num}:a{row.get('attempt')}"):
            parent, _ = refs.get(int(row["data"]["stackedOn"].split(":")[0]), (None, None))
            if parent and parent != node:
                yield node, parent

def wait_claim_edges(ticket: Mapping[str, Any], waiting: _Nodes, held: _Nodes) -> Iterator[_Edge]:
    for node, issue in waiting.items():
        paths = claim_scope_paths(ticket["ticket_scope"](issue["body"] or ""))
        for key, claim in held.items():
            if node[0] == key[0] and any(claim_overlap(a, b) for a in paths for b in claim["data"]["files"]):
                yield node, key

def wait_cell_edges(ticket: Mapping[str, Any], waiting: _Nodes, held: _Nodes, acquired: Mapping[str, float], rows: Iterable[Mapping[str, Any]], now: float, window: float) -> Iterator[_Edge]:
    deferrals: dict[_Node, Mapping[str, Any]] = {(str(r.get("repo")).lower(), r["ticket"]): r for r in rows if r["event"] in ("start_deferred", "ticket_started") and isinstance(r.get("ticket"), int)}
    for node in waiting.keys() & deferrals.keys():
        row = deferrals[node]
        updated = ticket["iso_time"](waiting[node]["updated_at"])
        if row["event"] == "start_deferred" and updated and updated.timestamp() + 1 <= row["ts"] and now - row["ts"] <= window:
            for overlap in row["data"]["overlaps"]:
                key: _Node = (node[0], overlap["ref"])
                if overlap["path"].startswith("coupled cell ") and key in held and acquired[held[key]["data"]["claim_id"]] <= row["ts"]:
                    yield node, key

def wait_waiting_issues(issues: _Nodes, excluded: Iterable[_Node], hold_label: str) -> dict[_Node, Mapping[str, Any]]:
    skip = set(excluded)
    return {node: issue for node, issue in issues.items() if node not in skip and "stage:todo" in (names := {label["name"] for label in issue["labels"]}) and hold_label not in names}

def wait_cycle_victim(group: Iterable[Any], claims: Iterable[tuple[Any, Any]], cells: Iterable[tuple[Any, Any]], held: Mapping[Any, Mapping[str, Any]], acquired: Mapping[str, float]) -> Any | None:
    members = set(group)
    candidates = {target for source, target in chain(claims, cells) if source in members and target in members}
    return max(candidates, key=lambda node: (acquired[held[node]["data"]["claim_id"]], node)) if candidates else None


JOURNAL_VERSION: int = 1
JOURNAL_COMMON: tuple[str, ...] = ("repo", "ticket", "pr", "head", "thread", "item", "attempt", "kind", "model", "arm")
_EXPERIMENT_SIDES: Mapping[str, tuple[str, str]] = {"builder": ("arm", "experiment"), "gate": ("gate_arm", "gate_experiment")}

def treatment_matches(experiments: Iterable[Mapping[str, Any]], arm: Any, side: Any, name: Any) -> bool:
    return arm == "treatment" and any(
        entry.get("side") == side and isinstance(names := entry.get("names"), list) and name in names for entry in experiments
    )

def stamp_experiment_arms(experiments: Iterable[Mapping[str, Any]], resolve: Callable[[Mapping[str, Any]], str]) -> dict[str, Any]:
    stamp: dict[str, Any] = {}
    for entry in experiments:
        arm_key, name_key = _EXPERIMENT_SIDES[entry["side"]]
        stamp[arm_key], stamp[name_key] = resolve(entry), entry["name"]
    return stamp

def parse_jsonl_rows(lines: Iterable[str | bytes]) -> Iterator[Any]:
    for line in lines:
        try:
            yield json.loads(line)
        except ValueError:
            continue

def find_assigned_arm(lines: Iterable[str], repo: Any, ticket: int, *, gate: bool = False) -> tuple[bool, Any]:
    for row in parse_jsonl_rows(reversed(lines if isinstance(lines, (list, tuple)) else list(lines))):
        if isinstance(row, dict) and row.get("event") == "assigned" and row.get("repo") == repo and row.get("ticket") == ticket:
            data = row.get("data")
            return True, (data.get("gate_arm") if isinstance(data, Mapping) else None) if gate else row.get("arm")
    return False, None

def build_journal_row(
    event: str, actor: Any, now: float, fields: Mapping[str, Any], *,
    runner_port: Callable[[], bool] | None = None, sha: Any = None,
    manifest: Mapping[str, Any] | None = None, via_tick: bool = False, version: int = JOURNAL_VERSION,
) -> tuple[dict[str, Any], str]:
    rest = dict(fields)
    row: dict[str, Any] = {"v": version, "ts": now, "event": event, "actor": actor, **{k: rest.pop(k, None) for k in JOURNAL_COMMON}}
    data: dict[str, Any] = {**(rest.pop("data", None) or {}), **rest}
    row["data"] = data
    job_id = data.get("job_id")
    if event == "job_ended" and isinstance(job_id, str) and JOB_KEY.fullmatch(job_id) and runner_port is not None and runner_port():
        row["job"], row["thread"] = job_id, None
    data["sha"] = sha
    data["manifest"] = manifest.get(row["arm"] or "control") if isinstance(manifest, Mapping) else None
    if via_tick:
        data["via_tick"] = True
    return row, json.dumps(row, default=str, separators=(",", ":")) + "\n"

def has_merged_row(raw_lines: Iterable[str | bytes], repo: Any, pr: Any) -> bool:
    return any(
        isinstance(row, dict) and row.get("event") == "merged" and row.get("repo") == repo and row.get("pr") == pr
        for row in parse_jsonl_rows(raw_lines)
    )

def nonempty_text(value: Any) -> str | None:
    return text if isinstance(value, str) and (text := value.strip()) else None

def valid_subject(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())

def valid_ts(value: Any) -> bool:
    if isinstance(value, bool):
        return False
    if isinstance(value, int):
        return abs(value) <= 10**18
    return isinstance(value, float) and value == value and abs(value) != float("inf")

def validate_decision(subject: Any, answer: Any, by: Any, source: Any) -> tuple[dict[str, str] | None, list[str]]:
    values: dict[str, str | None] = {
        "subject": subject if valid_subject(subject) else None, "answer": nonempty_text(answer),
        "by": nonempty_text(by), "source": nonempty_text(source),
    }
    bad = [key for key, val in values.items() if val is None]
    return (None, bad) if bad else (cast(dict[str, str], values), [])

def parse_decision_row(row: Any, subject: str) -> dict[str, Any] | None:
    if not isinstance(row, dict) or row.get("event") != "decision":
        return None
    ts, data = row.get("ts"), row.get("data")
    if not valid_ts(ts) or not isinstance(data, dict) or data.get("subject") != subject:
        return None
    answer, by, source = nonempty_text(data.get("answer")), nonempty_text(data.get("by")), nonempty_text(data.get("source"))
    if answer is None or by is None or source is None:
        return None
    return {"subject": subject, "answer": answer, "by": by, "source": source, "time": ts, "ts": ts}

def latest_decision_in_lines(lines: Iterable[str], subject: str) -> dict[str, Any] | None:
    if not valid_subject(subject):
        return None
    rev = reversed(lines if isinstance(lines, (list, tuple)) else list(lines))
    for row in parse_jsonl_rows(line for line in rev if '"decision"' in line):
        if (parsed := parse_decision_row(row, subject)) is not None:
            return parsed
    return None

def fold_open_attempt(rows: Iterable[Any], repo: Any, ticket: Any) -> dict[str, Any] | None:
    target, last = str(ticket), cast("dict[str, Any] | None", None)
    for row in rows:
        if not isinstance(row, dict) or row.get("repo") != repo or str(row.get("ticket")) != target:
            continue
        if (event := row.get("event")) == "ticket_started":
            last = row
        elif event == "attempt_ended":
            last = None
    return last

def gap_fields(card: Any, missing: str, looked: Any, topic: str | None = None) -> dict[str, Any]:
    card_text = str(card)
    return {"ticket": int(card_text) if card_text.isdigit() else None, "card": card_text, "missing": missing,
            "looked": looked, "topic": topic or " ".join(re.findall(r"[a-z0-9]+", missing.lower()))}


ALARM_STATE_KEY, ALARM_OWNER_SESSION = "alarms", "t1j"
ALARM_OWNER_IDS: re.Pattern[str] = re.compile(
    r"factory-zero-merge|factory-overnight-stall|factory-watchdog|harness-install-mismatch|partial-mac-ops-\d+-\d+"
    r"|lane-gate-rounds-shyamsivakumar-mac-ops-\d+|close-check-mac-ops-\d+-\d+|.+-MO-\d+|overnight-selftest"
    r"|learner-fast-speed|lane-fix-idle-.+|lane-repo-access-.+"
    r"|partial-.+|design-note-.+")  # Coordinator items, not Shyam's board (Coordinator 2026-12-07)
ALARM_PRODUCER_OWNED: re.Pattern[str] = re.compile(
    r"lane-gate-rounds-.+|prompt-merge-.+|lane-close-failed-.+|lane-merged-unreviewed-.+"
    r"|merge-pass-stuck-.+|factory-watchdog|factory-zero-merge"
    r"|factory-overnight-stall|recut-.+|proof-.+|overnight-selftest")
ALARM_USAGE: str = (
    "usage: alarms ack <alarm-id> <cause>   quiet that cause of that alarm for four hours\n"
    "       alarms status                       show the alarm keys and until when they are quiet\n")

def default_mute_path(root: str | Path | None = None) -> Path:
    base: str | Path | None = os.environ.get("OVERNIGHT_ROOT") if root is None else root
    if not base:
        coord = os.environ.get("MAC_OPS_COORDINATOR_DIR")
        base = (Path(coord) if coord else Path.home() / "Code" / "coordinator") / ".overnight"
    return Path(base).expanduser() / "run" / "mute-state.json"
def alarm_producer_owned(alarm_id: Any) -> bool:
    return ALARM_PRODUCER_OWNED.fullmatch(str(alarm_id)) is not None
def alarm_board_for(decisions: str | Path, alarm_id: Any) -> Path:
    if not ALARM_OWNER_IDS.fullmatch(str(alarm_id)):
        return Path(decisions)
    return Path(os.environ.get("COORDINATOR_OWNER_BOARD") or Path(decisions).with_name("mac-ops-owner.json"))
def alarm_with_owner(item: dict[str, Any] | None, owner: str = ALARM_OWNER_SESSION) -> dict[str, Any] | None:
    if not item:
        return item
    return {**item, "owner": owner} if item.get("owner") in (None, "", "shyam") else {"owner": owner, **item}
def parse_mute_state(text: str, state_key: str = ALARM_STATE_KEY) -> dict[str, Any]:
    try:
        data = json.loads(text)
    except ValueError as error:
        raise ValueError(f"the mute state is not readable: {error}") from error
    state = data.get(state_key) if isinstance(data, dict) else None
    return state if isinstance(state, dict) else {}
def parse_alarm_board(raw: bytes | str) -> dict[str, Any] | None:
    try:
        board = json.loads(raw)
    except ValueError:
        return None
    return board if isinstance(board, dict) and isinstance(board.get("items"), list) else None
def board_has_alarm(board: Mapping[str, Any] | None, alarm_id: Any) -> bool:
    return board is not None and any(isinstance(e, dict) and e.get("id") == alarm_id for e in board["items"])
def change_alarm_board(
    board: dict[str, Any], alarm_id: Any, action: str, item: dict[str, Any] | None, now: dt.datetime | None = None,
) -> tuple[dict[str, Any], bool]:
    kept = [e for e in board["items"] if not (isinstance(e, dict) and e.get("id") == alarm_id)]
    if action == "raise" and item is not None:
        kept.append(item)
    changed, board["items"], board["updated"] = kept != board["items"], kept, alarm_stamp(now)
    return board, changed
def alarm_shape(entry: Mapping[str, Any] | None) -> tuple[Any, str] | None:
    return None if entry is None else (entry.get("group"), cause_of(entry.get("cause") or entry.get("title")))
def alarm_board_event(
    board: Mapping[str, Any], alarm_id: Any, action: str, item: Mapping[str, Any] | None, suppressed: Iterable[str] = (),
) -> tuple[Any, ...] | None:
    quiet = frozenset(suppressed)
    held = next((e for e in board["items"] if isinstance(e, dict) and e.get("id") == alarm_id), None)
    if action == "raise" and item is not None:
        if "raise" not in quiet and (held is None or (alarm_id == "factory-watchdog" and alarm_causes(item) - alarm_causes(held))):
            return ("alarm_raised", item.get("group"))
        return None
    return None if action == "migrate" or held is None or "remove" in quiet else ("alarm_withdrawn", held.get("group"), "healed")
def alarm_journal_fields(path: str | Path, alarm_id: Any, event: tuple[Any, ...]) -> dict[str, Any]:
    fields: dict[str, Any] = {"alarm": alarm_id, "board": str(path), "group": event[1]}
    if event[0] == "alarm_withdrawn":
        reason = event[2] if len(event) > 2 else "healed"
        fields.update(healed=(reason == "healed"), reason=reason)
    return fields
def split_reconcile_active(active: Any, managed: Any = None) -> tuple[dict[Any, dict[str, Any]], set[Any]] | str:
    if not isinstance(active, dict) or isinstance(managed, (str, bytes)):
        return "alarms: invalid reconcile input"
    to_raise = {aid: {**item, "id": aid} for aid, item in active.items() if isinstance(item, dict)}
    to_heal = {aid for aid, item in active.items() if item is None}
    return (to_raise, to_heal) if len(to_raise) + len(to_heal) == len(active) else "alarms: invalid active alarm item"
def plan_reconcile_ops(
    to_raise: Mapping[Any, dict[str, Any]], to_heal: Iterable[Any], managed: Any = None, boards: Iterable[Mapping[str, Any]] = (),
) -> list[tuple[Any, str, dict[str, Any] | None]]:
    heal = set(to_heal)
    if callable(managed):
        for board in boards:
            heal.update(e.get("id") for e in board["items"] if isinstance(e, dict) and e.get("id") and managed(e["id"]) and e["id"] not in to_raise)
    elif managed is not None:
        heal.update(aid for aid in managed if aid not in to_raise)
    return [(a, "remove", None) for a in sorted(heal)] + [(a, "raise", i) for a, i in to_raise.items()]
def alarm_suppress_actions(action: str, already_paged: bool) -> tuple[str, ...]:
    return ("remove",) if action == "quiet" else (("raise",) if action == "raise" and already_paged else ())
def update_published_alarm_state(
    state: Any, alarm_id: Any, key: str, action: str, result: Any, already_paged: bool,
    raised_ids: Iterable[Any], healed_ids: Iterable[Any], now: dt.datetime | None = None,
) -> bool:
    healed, raised_set = set(healed_ids), set(raised_ids)
    if not (isinstance(state, dict) and result != "failed" and (
        alarm_id in healed or (key in state and (alarm_id in raised_set or (alarm_id == "factory-watchdog" and already_paged and action == "raise")))
    )):
        return False
    if alarm_id in healed:
        clear_alarm_raised(state, alarm_id)
    else:
        for k, r in state.items():
            if alarm_id == "factory-watchdog" and k != key and k.startswith("factory-watchdog|") and isinstance(r, dict):
                r.pop("paged", None)
        state[key]["paged"] = state[key].get("paged") or alarm_stamp(now)
    return True
def format_alarm_status(state: Mapping[str, Any]) -> list[str]:
    if not state:
        return ["alarms: no alarm key is recorded"]
    return [f"{k}\n  cause: {r.get('cause', '')}\n  quiet until: {r.get('until') or 'not acknowledged'}" for k in sorted(state) for r in (mute_entry(state, k),)]


DEFAULT_DECISION_QUEUE_PATH: str = "~/.local/state/coordinator/decision-queue.json"
DECISION_IRREVERSIBLE: frozenset[str] = frozenset(("merge_hold", "spend", "permissions", "delete_data", "merge_authority", "deny_rules", "force_push", "ascend"))
DECISION_CATEGORY_ALIASES: Mapping[str, str] = {"merge_holds": "merge_hold", "deleting_data": "delete_data", "permission": "permissions", "deny_rule": "deny_rules"}

def decision_queue_path(path: str | Path | None = None) -> str:
    return str(path) if path is not None else (os.environ.get("COORD_DECISION_QUEUE") or os.path.expanduser(DEFAULT_DECISION_QUEUE_PATH))
def clean_decision_text(text: Any) -> str:
    return " ".join(str(text).split())
def is_positive_finite(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value > 0
def format_decision_utc(ts: Any) -> str:
    return dt.datetime.fromtimestamp(ts, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if is_positive_finite(ts) else "unknown"
def decision_is_fresh(rec: Mapping[str, Any] | None, entry: Any) -> bool:
    return rec is not None and isinstance(entry, dict) and (entry.get("prior_ts") is None or bool(rec["ts"] > entry["prior_ts"]))
def parse_decision_ts(val: Any) -> float:
    if isinstance(val, bool) or val is None:
        raise ValueError(f"invalid timestamp: {val!r}")
    try:
        ts = float(val)
    except (TypeError, ValueError, OverflowError):
        if not (raw := nonempty_text(val)):
            raise ValueError(f"invalid timestamp: {val!r}") from None
        parsed = dt.datetime.fromisoformat(raw[:-1] + "+00:00" if raw.endswith("Z") else raw)
        ts = (parsed if parsed.tzinfo else parsed.replace(tzinfo=dt.timezone.utc)).timestamp()
    if not math.isfinite(ts) or ts <= 0:
        raise ValueError(f"invalid timestamp: {val!r}")
    return ts
def validate_decision_item(item: Any, now_ts: float) -> dict[str, Any]:
    if not isinstance(item, dict):
        raise ValueError("decision item must be a dict")
    subj = item["subject"] if "subject" in item else item.get("id")
    if not isinstance(subj, str) or not subj.strip() or "\x00" in subj:
        raise ValueError("decision subject must be a non-empty string")
    raw_cat = None if ("irreversible" in item and item["irreversible"] is not True) else nonempty_text(item["category"] if "category" in item else item.get("kind"))
    norm = re.sub(r"[\s-]+", "_", raw_cat.lower()) if raw_cat else ""
    cat, dval = DECISION_CATEGORY_ALIASES.get(norm, norm), nonempty_text(item.get("default"))
    if cat not in DECISION_IRREVERSIBLE or dval is None:
        raise ValueError(f"refused decision {subj!r}: irreversible category and default required")
    deadline, raw_title, raw_opts = parse_decision_ts(item.get("deadline")), item.get("title"), item.get("options")
    if (raw_title is not None and not isinstance(raw_title, str)) or (raw_opts is not None and (not isinstance(raw_opts, (list, tuple)) or any(nonempty_text(o) is None for o in raw_opts))):
        raise ValueError("invalid decision title or options")
    return {"subject": subj, "category": cat, "title": nonempty_text(raw_title) or subj, "default": dval, "deadline": deadline,
            "enqueued_at": now_ts, "prior_ts": None, "group": nonempty_text(item.get("group")) or cat, "options": [o.strip() for o in (raw_opts or [])]}
def parse_decision_queue(text: str) -> dict[str, Any]:
    def _bad(tok: str) -> Any:
        raise ValueError(tok)
    data = json.loads(text, parse_constant=_bad)
    if not isinstance(data, dict) or not isinstance(data.get("items"), dict):
        raise ValueError("corrupt decision queue")
    return data
def decision_sort_key(pair: tuple[str, Any]) -> tuple[float, float, str]:
    subj, entry = pair
    dl, enq = (entry.get("deadline"), entry.get("enqueued_at")) if isinstance(entry, dict) else (None, None)
    return (float(dl) if dl is not None and is_positive_finite(dl) else math.inf, float(enq) if enq is not None and is_positive_finite(enq) else 0.0, subj)
def build_decision_fallback_card(rec: Mapping[str, Any]) -> dict[str, Any]:
    return {"id": rec["subject"], "group": rec.get("group") or rec["category"], "kind": "action", "title": clean_decision_text(rec["title"]),
            "why": f"decision_queue write failed; default={rec['default']} deadline={format_decision_utc(rec['deadline'])}",
            **({"options": [{"label": o} for o in rec["options"]]} if rec.get("options") else {})}
def archived_decision_subjects(lines: Iterable[str]) -> set[str]:
    subjects: set[str] = set()
    for row in parse_jsonl_rows(ln for ln in lines if '"decision"' in ln or '"decision_answered"' in ln):
        if not isinstance(row, dict):
            continue
        if row.get("event") == "decision_answered" and row.get("actor") == "coordq":
            subject = row.get("item")
        elif row.get("event") == "decision" and isinstance(data := row.get("data"), dict) and all(nonempty_text(data.get(f)) for f in ("answer", "by", "source")):
            subject = data.get("subject")
        else:
            continue
        if nonempty_text(subject):
            subjects.add(cast(str, subject))
    return subjects
def dedup_decision_entry(items: Mapping[str, Any], rec: Mapping[str, Any], *, once: bool = False) -> tuple[dict[str, Any], bool] | None:
    if (subj := rec["subject"]) not in items:
        return None
    if not isinstance(existing := items[subj], dict):
        raise ValueError(f"corrupt entry for {subj}")
    updated = bool(once and existing.get("title") != rec["title"])
    if updated:
        existing["title"] = rec["title"]
    return dict(existing), updated
def decision_choice_allowed(entry: Mapping[str, Any], choice: Any, now_ts: float) -> bool:
    options, dl = entry.get("options"), entry.get("deadline")
    return bool(nonempty_text(choice) and (not options or choice in options) and dl is not None and is_positive_finite(dl) and now_ts < dl)
def decision_due_default(entry: Mapping[str, Any], now_ts: float) -> str | None:
    dl, dval = entry.get("deadline"), nonempty_text(entry.get("default"))
    return dval if dl is not None and is_positive_finite(dl) and now_ts >= dl else None
def pending_decision_rows(items: Mapping[str, Any], latest_decision: Callable[[str], Mapping[str, Any] | None]) -> list[dict[str, Any]]:
    return [e for s, e in sorted(items.items(), key=decision_sort_key) if isinstance(e, dict) and not decision_is_fresh(latest_decision(s), e)]
def format_decision_batch(rows: Iterable[Mapping[str, Any]]) -> str:
    entries = list(rows)
    return "" if not entries else "\n".join([f"Pending irreversible decisions ({len(entries)}):"] + [
        f"{i}. [{clean_decision_text(e.get('category', ''))}] {clean_decision_text(e.get('subject', ''))} — {clean_decision_text(e.get('title') or e.get('subject', ''))} "
        f"(default: {clean_decision_text(e.get('default', ''))}, deadline: {format_decision_utc(e.get('deadline'))}"
        + (f", options: {' / '.join(clean_decision_text(o) for o in (e.get('options') or []))})" if e.get("options") else ")")
        for i, e in enumerate(entries, 1)])


JOURNAL_INBOX_WAIT, JOURNAL_SIDE_EFFECT_WINDOW = 2, 600
JOURNAL_LEGACY_DIR, JOURNAL_DEFAULT_DIR = "~/Library/Logs/coordinator", "~/.local/state/coordinator/journal"
JOURNAL_RECEIPT_PATH, FACTORY_STATE_DEFAULT = "~/.local/state/mac-ops/coordinator-installation.json", "~/Code/coordinator/factory"
def runner_port_enabled(config_path: str | Path | None = None) -> bool:
    config = str(config_path) if config_path is not None else (os.environ.get("COORDQ_TICKETS_CONFIG") or os.path.expanduser("~/.coordinator/tickets.json"))
    try:
        with open(config, encoding="utf-8") as handle: return json.load(handle)["RUNNER_PORT"] is True
    except (OSError, ValueError, TypeError, KeyError, RecursionError): return False
def merge_journal_lines(src_lines: Iterable[str], dest_lines: Iterable[str] = ()) -> list[str]:
    lines = list(src_lines); seen = set(lines)
    return lines + [line for line in dest_lines if line not in seen]
def merge_journal_file(src: str | Path, dest: str | Path) -> None:
    with open(src) as fh: lines = fh.readlines()
    if os.path.exists(dest):
        with open(dest) as fh: lines = merge_journal_lines(lines, fh.readlines())
    tmp = f"{dest}.tmp"
    with open(tmp, "w") as fh: fh.writelines(lines)
    os.replace(tmp, dest)
def migrate_legacy_journal(new: str | Path, old: str | Path) -> None:
    marker = os.path.join(str(new), ".migrated")
    if not os.path.isdir(old) or os.path.exists(marker): return
    with file_lock(os.path.join(str(new), ".migrate.lock")):
        if os.path.exists(marker): return
        for path in glob.glob(os.path.join(str(old), "events-*.jsonl")): merge_journal_file(path, os.path.join(str(new), os.path.basename(path)))
        open(marker, "w").close()
def resolve_journal_dir(default_dir: str = JOURNAL_DEFAULT_DIR, legacy_dir: str = JOURNAL_LEGACY_DIR, migrated: set[str] | None = None, migrate: Callable[[str, str], None] = migrate_legacy_journal) -> str:
    if override := os.environ.get("COORD_JOURNAL_DIR"): return override
    new = os.path.expanduser(default_dir)
    if migrated is None or new not in migrated:
        if migrated is not None: migrated.add(new)
        migrate(new, os.path.expanduser(legacy_dir))
    return new
def journal_month_filename(now: float) -> str: return time.strftime("events-%Y-%m.jsonl", time.gmtime(now))
def journal_prev_month_ts(now: float) -> float:
    year, month = time.gmtime(now)[:2]; return float(calendar.timegm((year, month, 1, 0, 0, 0)) - 86400)
def journal_month_paths(base: str | Path | Callable[[float], str], now: float, *, newest_first: bool = False) -> tuple[str, ...]:
    make = base if callable(base) else (lambda ts: os.path.join(str(base), journal_month_filename(ts)))
    curr, prev = make(now), make(journal_prev_month_ts(now))
    return (curr, prev) if newest_first else tuple(sorted({prev, curr}))
def journal_spool_path(default_dir: str = JOURNAL_DEFAULT_DIR) -> str: return os.path.abspath(os.environ.get("COORD_JOURNAL_DIR") or os.path.expanduser(default_dir)) + ".spool"
def journal_event_files(directory: str | Path, *, reverse: bool = False) -> list[str]: return sorted(glob.glob(os.path.join(str(directory), "events-*.jsonl")), reverse=reverse)
def read_journal_lines(path: str | Path, *, encoding: str | None = None, errors: str | None = None) -> tuple[list[str] | None, str | None]:
    try:
        with open(path, encoding=encoding, errors=errors) as fh: return fh.readlines(), None
    except FileNotFoundError: return None, None
    except (OSError, UnicodeDecodeError) as exc: return None, str(exc)
def parse_ticket_number(ticket: Any) -> int | None:
    try: return int(ticket)
    except (TypeError, ValueError): return None
def read_installation_receipt(path: str | Path = JOURNAL_RECEIPT_PATH) -> dict[str, Any]:
    resolved = os.path.expanduser(str(path))
    if not os.path.exists(resolved): return {}
    with open(resolved) as fh: return cast(dict[str, Any], json.load(fh))
def load_factory_experiments(module_file: str | Path = __file__) -> tuple[list[dict[str, Any]], list[str]]:
    here = os.path.dirname(os.path.realpath(str(module_file)))
    for candidate in (os.path.join(here, "..", "config", "factory.json"), os.path.expanduser("~/.coordinator/factory.json")):
        if os.path.exists(candidate):
            try:
                with open(candidate) as fh: return valid_experiments(json.load(fh).get("experiments", []))
            except (OSError, ValueError, AttributeError) as exc: return [], [f"{candidate} unreadable, no experiment registered: {exc}"]
    return [], []
def factory_state_dir() -> str: return os.environ.get("COORD_FACTORY_DIR") or os.path.expanduser(FACTORY_STATE_DEFAULT)
def load_factory_state(state_dir: str | Path) -> tuple[dict[str, Any] | None, str | None]:
    path = os.path.join(str(state_dir), "state.json")
    if not os.path.exists(path): return {}, None
    try:
        with open(path) as fh: state = json.load(fh)
    except (OSError, ValueError) as exc: return None, f"{path} unreadable, no promotion applies: {exc}"
    return (state, None) if isinstance(state, dict) else (None, f"{path} is not an object, no promotion applies")
def append_journal_row(
    row: dict[str, Any], line: str, directory: str | Path, path_for: Callable[[float], str], *,
    write: Callable[[int, bytes], int] | None = None, lock: int = fcntl.LOCK_EX,
    has_merged: Callable[[Iterable[str | bytes], Any, Any], bool] = has_merged_row,
) -> dict[str, Any] | None:
    now, event = row["ts"], row["event"]; os.makedirs(directory, exist_ok=True); curr = path_for(now)
    paths = sorted({path_for(journal_prev_month_ts(now)), curr}) if event == "merged" else [curr]
    fds: list[tuple[str, int]] = []
    try:
        for p in paths: fd = os.open(p, os.O_RDWR | os.O_CREAT, 0o644); fds.append((p, fd)); fcntl.flock(fd, lock)
        if event == "merged":
            repo, pr = row.get("repo"), row.get("pr")
            for _, fd in fds:
                os.lseek(fd, 0, os.SEEK_SET)
                if has_merged(os.read(fd, 1 << 28).splitlines(), repo, pr): return None
        wfd = next(fd for p, fd in fds if p == curr); os.lseek(wfd, 0, os.SEEK_END); (write or os.write)(wfd, line.encode())
    finally:
        for _, fd in fds: os.close(fd)
    return row
