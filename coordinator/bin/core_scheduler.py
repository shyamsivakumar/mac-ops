from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence, Set as AbstractSet
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import fcntl, glob, json, math, os, re, sys, time
from pathlib import Path
from typing import Any, IO, Literal, NoReturn, Optional, TypeVar, Union, overload

ROOT, _MAX_TS = Path(__file__).resolve().parents[2], 253402300799
Row = dict[str, Any]
Turn = tuple[float, str, str, float, int, int, int]
_T = TypeVar("_T")

def quota_path(path: str | Path | None = None) -> Path:
    return Path(path or os.environ.get("COORD_QUOTA_PATH") or ROOT / "policy/quota.jsonl")
def day_of(ts: float) -> str:
    return time.strftime("%Y-%m-%d", time.gmtime(ts))
def parse_iso(text: Any) -> float:
    if isinstance(text, (int, float)) and not isinstance(text, bool): return float(text)
    return datetime.fromisoformat(str(text).replace("Z", "+00:00")).timestamp()

@overload
def _num(v: Any) -> float: ...
@overload
def _num(v: Any, cast: Callable[[Any], _T]) -> _T: ...
def _num(v: Any, cast: Callable[[Any], Any] = float) -> Any:
    if isinstance(v, bool) or not isinstance(v, (int, float, str)): raise ValueError
    return cast(v)

def _load(text: str) -> tuple[list[Row], int]:
    rows: list[Row] = []
    bad = 0
    for line in text.splitlines():
        if not line.strip(): continue
        try: row = json.loads(line)
        except json.JSONDecodeError: bad += 1; continue
        if isinstance(row, dict): rows.append(row)
        else: bad += 1
    return rows, bad
def _cursor(rows: Sequence[Row]) -> tuple[dict[str, Any], float]:
    for row in reversed(rows):
        if row.get("kind") == "cursor" and isinstance(row.get("files"), dict):
            return dict(row["files"]), float(row.get("journal_ts") or 0)
    return {}, 0.0
def spend_through(rows: Iterable[Row], provider: str, day: str, until: float | None = None) -> float:
    total = 0.0
    for r in rows:
        if r.get("kind") != "usage" or r.get("provider") != provider or r.get("day") != day: continue
        at = r.get("at", r.get("ts"))
        if until is not None and not (isinstance(at, (int, float)) and at <= until): continue
        try: total += _num(r.get("spend") or 0)
        except ValueError: pass
    return total

def _locked(path: str | Path, build: Callable[[list[Row], int], tuple[Iterable[Row], _T]]) -> _T:
    target = Path(path); target.parent.mkdir(parents=True, exist_ok=True)
    with open(target, "a+", encoding="utf-8") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX); fh.seek(0)
        rows, bad = _load(fh.read()); new, result = build(rows, bad)
        blob = "".join(json.dumps(r, separators=(",", ":")) + "\n" for r in new)
        if blob: fh.seek(0, os.SEEK_END); fh.write(blob); fh.flush()
        return result
def _turn(rec: Any) -> Turn | Literal["bad"] | None:
    if not isinstance(rec, dict): return "bad"
    msg = rec.get("message")
    if rec.get("type") != "message" or not isinstance(msg, dict) or msg.get("role") != "assistant": return None
    usage = msg.get("usage")
    if not isinstance(usage, dict): return None
    cost = {} if usage.get("cost") is None else usage.get("cost")
    if not isinstance(cost, dict): return "bad"
    try:
        provider: str = msg.get("provider") or "unknown"
        model: str = msg.get("model") or "unknown"
        return (parse_iso(rec["timestamp"]), provider, model, _num(cost.get("total") or 0),
                _num(usage.get("input") or 0, int), _num(usage.get("output") or 0, int), _num(usage.get("cacheRead") or 0, int))
    except (KeyError, TypeError, ValueError, AttributeError): return "bad"

def _runner_enabled() -> bool:
    override = os.environ.get("COORDQ_TICKETS_CONFIG")
    config = Path(override) if override else Path.home() / ".coordinator/tickets.json"
    try:
        if not override and not config.exists(): config = ROOT / "coordinator/config/tickets.json"
        return json.loads(config.read_text(encoding="utf-8"))["RUNNER_PORT"] is True
    except (OSError, ValueError, KeyError, TypeError, RecursionError): return False
def _runner_rows(ev: Mapping[str, Any], now: float) -> Iterator[Row]:
    data, at = ev.get("data"), ev.get("ts")
    if not isinstance(data, dict) or not isinstance(at, (int, float)) or type(at) not in (int, float) or not 0 <= at <= _MAX_TS: return
    job, outcome, provider, head = data.get("job_id"), data.get("outcome"), data.get("provider"), ev.get("head")
    if not all(isinstance(v, str) and v for v in (job, outcome, provider)) or (head is not None and not isinstance(head, str)): return
    common: Row = {"provider": provider, "day": day_of(at), "at": at, "ts": now, "completion": [job, head, outcome], "source": "job_ended"}
    model, cost, tokens = data.get("model", ev.get("model")), data.get("cost_usd"), data.get("tokens")
    if isinstance(model, str) and isinstance(tokens, dict) and isinstance(cost, (int, float)) and type(cost) in (int, float) and 0 <= cost < float("inf"):
        counts = {"input": tokens.get("input"), "output": tokens.get("output"), "cacheRead": tokens.get("cacheRead", 0)}
        if all(isinstance(v, int) and type(v) is int and v >= 0 for v in counts.values()):
            yield {**common, "kind": "usage", "model": model, "spend": cost, **counts}
    kind = data.get("kind", ev.get("kind"))
    if outcome != "refused" or kind not in ("quota_or_billing", "rate_limit"): return
    if kind == "quota_or_billing": yield {**common, "kind": "limit"}
    reset = data.get("reset")
    if isinstance(reset, (int, float)) and type(reset) in (int, float) and at < reset <= _MAX_TS:
        yield {**common, "kind": "reset", "at": reset}

def read_rows(path: str | Path) -> tuple[list[Row], int]:
    target = Path(path)
    rows, bad = _load(target.read_text(encoding="utf-8", errors="replace") if target.exists() else "")
    if any(row.get("source") == "job_ended" for row in rows) and not _runner_enabled():
        rows = [row for row in rows if row.get("source") != "job_ended"]
    return rows, bad
def refusal(provider: str, at: float | None = None, spend: float | None = None, path: str | Path | None = None, source: str = "refusal") -> Row:
    target, when = quota_path(path), time.time() if at is None else float(at); day = day_of(when)
    def build(rows: list[Row], bad: int) -> tuple[list[Row], Row]:
        kept = [row for row in rows if row.get("source") != "job_ended"]
        value = float(spend) if spend is not None else spend_through(kept, provider, day, when)
        row: Row = {"kind": "limit", "provider": provider, "day": day, "spend": value, "at": when, "source": source, "ts": time.time()}
        return [row], row
    return _locked(target, build)
def reset_event(provider: str, at: int | float | str, source: str, path: str | Path | None = None) -> Row:
    when = parse_iso(at) if isinstance(at, str) else float(at)
    def build(rows: list[Row], bad: int) -> tuple[list[Row], Row]:
        row: Row = {"kind": "reset", "provider": provider, "at": when, "source": source, "ts": time.time()}
        return [row], row
    return _locked(quota_path(path), build)

def state(provider: str, path: str | Path | None = None, now: float | None = None) -> Row:
    target, ts = quota_path(path), time.time() if now is None else float(now); day = day_of(ts)
    rows, malformed = read_rows(target); spend = spend_through(rows, provider, day, None)
    limits = [r for r in rows if r.get("kind") == "limit" and r.get("provider") == provider and r.get("day") == day]
    runner_at = max((r["at"] for r in limits if r.get("source") == "job_ended"), default=None)
    limit = spend_through(rows, provider, day, runner_at) if runner_at is not None else float(limits[-1]["spend"]) if limits else None
    future = [float(r["at"]) for r in rows if r.get("kind") == "reset" and r.get("provider") == provider and isinstance(r.get("at"), (int, float)) and float(r["at"]) >= ts]
    models: defaultdict[str, dict[str, Any]] = defaultdict(lambda: {"spend": 0.0, "input": 0, "output": 0, "cacheRead": 0})
    for r in rows:
        if r.get("kind") == "usage" and r.get("provider") == provider and r.get("day") == day:
            m = models[r.get("model") or "unknown"]
            try: m["spend"] += _num(r.get("spend") or 0); m["input"] += _num(r.get("input") or 0, int); m["output"] += _num(r.get("output") or 0, int); m["cacheRead"] += _num(r.get("cacheRead") or 0, int)
            except ValueError: pass
    remaining = None if not limit else max(0.0, (limit - spend) / limit)
    return {"provider": provider, "day": day, "spend": spend, "limit": limit, "remaining": remaining, "next_reset": (future[-1] if future else None), "models": dict(models), "malformed": malformed}

def sample(
    pi_root: str | Path | None = None,
    path: str | Path | None = None,
    now: float | None = None,
    journal_dir: str | Path | None = None,
) -> Row:
    root = Path(pi_root or os.environ.get("COORD_PI_ROOT") or Path.home() / ".pi")
    target, ts = quota_path(path), time.time() if now is None else float(now)
    jdir = Path(journal_dir or os.environ.get("COORD_JOURNAL_DIR") or Path.home() / ".local/state/coordinator/journal")
    runner_enabled = _runner_enabled()
    def build(rows: list[Row], bad: int) -> tuple[list[Row], Row]:
        completions: set[tuple[str, str]] = {
            (json.dumps(row["completion"]), row["kind"]) for row in rows
            if runner_enabled and isinstance(row.get("completion"), list) and isinstance(row.get("kind"), str)
        }
        files, jts = _cursor(rows)
        buckets: defaultdict[tuple[str, str, str, float], list[Any]] = defaultdict(lambda: [0.0, 0, 0, 0])
        skipped = malformed = 0
        for session in sorted(glob.glob(str(root / "*" / "sessions" / "**" / "*.jsonl"), recursive=True)):
            if os.path.islink(session) or not os.path.isfile(session): continue
            start = int(files.get(session, 0))
            try: fd = os.open(session, os.O_RDONLY | int(getattr(os, "O_NOFOLLOW", 0)))
            except OSError: skipped += 1; continue
            try:
                with os.fdopen(fd, "r", encoding="utf-8", errors="replace") as fh:
                    fh.seek(start); chunk, end = fh.read(), fh.tell()
            except OSError: skipped += 1; continue
            for line in chunk.splitlines():
                if not line.strip(): continue
                try: rec = json.loads(line)
                except json.JSONDecodeError: malformed += 1; continue
                turn = _turn(rec)
                if turn == "bad": malformed += 1; continue
                if turn is None: continue
                turn_ts, p, m, spend, i, o, c = turn; b = buckets[(day_of(turn_ts), p, m, turn_ts)]
                b[0] += spend; b[1] += i; b[2] += o; b[3] += c
            files[session] = end
        new: list[Row] = [{"kind": "usage", "day": d, "provider": p, "model": m, "spend": v[0], "input": v[1], "output": v[2], "cacheRead": v[3], "at": at, "ts": ts} for (d, p, m, at), v in sorted(buckets.items())]
        merged = [row for row in rows if row.get("source") != "job_ended"] + new
        newest = jts
        if jdir.is_dir():
            for jpath in sorted(jdir.glob("events-*.jsonl")):
                try: text = jpath.read_text(encoding="utf-8", errors="replace")
                except OSError: skipped += 1; continue
                for line in text.splitlines():
                    if not line.strip(): continue
                    try: ev = json.loads(line)
                    except json.JSONDecodeError: malformed += 1; continue
                    if isinstance(ev, dict) and runner_enabled and ev.get("event") == "job_ended":
                        for row in _runner_rows(ev, ts):
                            key = (json.dumps(row["completion"]), row["kind"])
                            if key not in completions:
                                completions.add(key)
                                new.append(row)
                        continue
                    if not isinstance(ev, dict) or not isinstance(ev.get("ts"), (int, float)) or ev["ts"] <= jts: continue
                    newest = max(newest, float(ev["ts"]))
                    raw_data = ev.get("data")
                    data: dict[str, Any] = raw_data if isinstance(raw_data, dict) else {}
                    prov = data.get("provider") or ev.get("provider")
                    if ev.get("event") == "provider_exhausted" and isinstance(prov, str) and prov:
                        at = float(ev["ts"]); day = day_of(at)
                        new += [{"kind": "limit", "provider": prov, "day": day, "spend": spend_through(merged, prov, day, at), "at": at, "source": "journal", "ts": ts}]
                        reset_at = data.get("reset_at")
                        if isinstance(reset_at, (int, float)):
                            new += [{"kind": "reset", "provider": prov, "at": float(reset_at), "source": "journal", "ts": ts}]
        new.append({"kind": "cursor", "files": files, "journal_ts": newest, "skipped": skipped, "malformed": malformed + bad, "sampled_at": ts})
        return new, {"rows": sum(row["kind"] == "usage" for row in new), "skipped": skipped, "malformed": malformed + bad, "journal_ts": newest}
    return _locked(target, build)

def report(path: str | Path | None = None, now: float | None = None, file: IO[str] | None = None) -> None:
    target, ts, out = quota_path(path), time.time() if now is None else float(now), file or sys.stdout
    day, rows, malformed = day_of(ts), *read_rows(target)
    print("quota day %s (UTC)" % day, file=out)
    providers = sorted({p for r in rows if r.get("kind") == "usage" and r.get("day") == day for p in (r.get("provider"),) if isinstance(p, str)})
    for provider in providers:
        st = state(provider, path=target, now=ts)
        for model, v in sorted(st["models"].items(), key=lambda kv: -kv[1]["spend"]):
            print("%s %s spend=%.4f in=%d out=%d cache=%d" % (provider, model, v["spend"], v["input"], v["output"], v["cacheRead"]), file=out)
        print("  state spend=%.4f limit=%s remaining=%s next_reset=%s" % (st["spend"], "none" if st["limit"] is None else "%.4f" % st["limit"], "n/a" if st["remaining"] is None else "%.2f%%" % (100 * st["remaining"]), "none" if st["next_reset"] is None else time.strftime("%Y-%m-%dT%H:%MZ", time.gmtime(st["next_reset"]))), file=out)
    print("malformed_lines=%d" % malformed, file=out)

LISTS: tuple[str, ...] = ("build", "fix", "review", "panel")
ROUTER_INSTANCE, ROUTE_PREFIX, DEFAULT_CHAIN = "router", "task/", "standard"
class ModelsError(ValueError): pass

def nonempty_string(value: Any) -> bool:
    return isinstance(value, str) and bool(value)
def reject_constant(token: str) -> NoReturn:
    raise ValueError(f"{token} is not a JSON value")
def identity(selection: Any) -> str:
    if not isinstance(selection, dict): return ""
    instance, model = selection.get("instanceId"), str(selection.get("model") or "").split("/")[-1]
    return f"{instance}:{model}" if instance and model else ""
def same_selection(a: Any, b: Any) -> bool:
    return (isinstance(a, dict) and isinstance(b, dict) and bool(a.get("instanceId")) and bool(a.get("model"))
            and a.get("instanceId") == b.get("instanceId") and a.get("model") == b.get("model"))

def is_router(entry: Any) -> bool:
    """Whether an entry runs on the router instance."""
    selection = entry.get("selection") if isinstance(entry, dict) else None
    return isinstance(selection, dict) and selection.get("instanceId") == ROUTER_INSTANCE
def validate_router(entry: Mapping[str, Any], list_name: str) -> None:
    chains = entry.get("chains")
    if not isinstance(chains, dict) or not chains:
        raise ModelsError(f"models.json {list_name} router entry needs a non-empty chains table: {entry!r}")
    for chain, models in chains.items():
        if not (nonempty_string(chain) and isinstance(models, list) and models and all(nonempty_string(m) for m in models)):
            raise ModelsError(f"models.json {list_name} router chain {chain!r} must be a non-empty list of models: {entry!r}")
    routes = entry.get("routes")
    if not isinstance(routes, dict) or not routes:
        raise ModelsError(f"models.json {list_name} router entry needs a non-empty routes table: {entry!r}")
    for task_type, chain in routes.items():
        if not (nonempty_string(task_type) and nonempty_string(chain) and chain in chains):
            raise ModelsError(f"models.json {list_name} router route {task_type!r} must name a chain: {entry!r}")
    if DEFAULT_CHAIN not in chains:
        raise ModelsError(f"models.json {list_name} router entry needs a {DEFAULT_CHAIN!r} chain: {entry!r}")
def validate(data: Any) -> dict[str, Any]:
    if not isinstance(data, dict): raise ModelsError("models.json must be an object")
    for name in LISTS:
        entries = data.get(name)
        if not isinstance(entries, list) or not entries:
            raise ModelsError(f"models.json needs a non-empty {name} list")
        seen: set[str] = set()
        for entry in entries:
            selection = entry.get("selection") if isinstance(entry, dict) else None
            if not (isinstance(selection, dict) and all(nonempty_string(selection.get(k)) for k in ("instanceId", "model"))
                    and all(nonempty_string(entry.get(k)) for k in ("id", "vendor"))):
                raise ModelsError(f"models.json {name} entry needs id, vendor and a selection with instanceId and model: {entry!r}")
            for key in ("leads", "only"):
                types = entry.get(key, [])
                if not (isinstance(types, list) and all(nonempty_string(t) for t in types)):
                    raise ModelsError(f"models.json {name} entry {key} must be a list of task types: {entry!r}")
            if "maxConcurrent" in entry:
                cap = entry["maxConcurrent"]
                if not isinstance(cap, int) or isinstance(cap, bool) or cap < 1:
                    raise ModelsError(f"models.json {name} entry maxConcurrent must be a positive integer: {entry!r}")
            if is_router(entry): validate_router(entry, name)
            if entry["id"] in seen: raise ModelsError(f"models.json {name} lists {entry['id']} twice")
            seen.add(entry["id"])
    return data

def chain_of(entry: Mapping[str, Any], task_type: str | None = None) -> str:
    routes = entry.get("routes") or {}
    route = routes.get(task_type) if isinstance(routes, Mapping) else None
    return route if isinstance(route, str) and route else DEFAULT_CHAIN
def router_route(selection: Any) -> str | None:
    model = str(selection.get("model") or "") if isinstance(selection, dict) else ""
    return model[len(ROUTE_PREFIX):] if model.startswith(ROUTE_PREFIX) else None
def route_of(entry: Mapping[str, Any], task_type: str | None = None) -> str:
    return f"{ROUTE_PREFIX}{chain_of(entry, task_type)}"
def selection_for(entry: Mapping[str, Any], task_type: str | None = None) -> dict[str, Any]:
    sel: dict[str, Any] = entry["selection"]
    return {**sel, "model": route_of(entry, task_type)} if is_router(entry) else sel
def chain_models(entry: Mapping[str, Any]) -> list[str]:
    models: list[str] = []
    for chain in (entry.get("chains") or {}).values():
        for model in chain:
            if model not in models:
                models.append(model)
    return models

def read_router_chain(route: Any, source_path: str | Path) -> list[str] | None:
    if not isinstance(route, str) or not route.startswith(ROUTE_PREFIX): return None
    try:
        with open(source_path, encoding="utf-8") as f:
            source = f.read()
    except (OSError, UnicodeError): return None
    routes = re.search(r"const ROUTES: Record<string, string\[\]> = \{(.*?)\n\};", source, re.S)
    chain = re.search(r"^\s*" + re.escape(route[len(ROUTE_PREFIX):]) + r":\s*\[([^\]]*)\]", routes.group(1), re.M) if routes else None
    if not chain: return None
    try: entries = json.loads("[" + chain.group(1).rstrip().rstrip(",") + "]")
    except ValueError: return None
    return entries if isinstance(entries, list) and entries and all(isinstance(m, str) and "/" in m for m in entries) else None
def _executed_models(value: Any) -> list[str]:
    if isinstance(value, dict):
        found = [value["executedModel"]] if nonempty_string(value.get("executedModel")) else []
        return found + [m for child in value.values() for m in _executed_models(child)]
    if isinstance(value, list):
        return [m for child in value for m in _executed_models(child)]
    return []
def read_json(file_path: str | Path) -> Any:
    try:
        with open(file_path) as f:
            return json.load(f, parse_constant=reject_constant)
    except FileNotFoundError: raise
    except OSError as e: raise ModelsError(f"{file_path} cannot be read: {e}") from e
    except ValueError as e: raise ModelsError(f"{file_path} is not valid JSON text: {e}") from e

_StrSet = AbstractSet[str]
_BlockedFn = Callable[[], _StrSet]
_IdsFn = Callable[[Mapping[str, Any]], _StrSet]
_EntriesFn = Callable[[str], Sequence[Row]]

def _resolve_blocked(blocked: _StrSet | None, blocked_identities_fn: _BlockedFn | None) -> _StrSet:
    return blocked if blocked is not None else (blocked_identities_fn() if blocked_identities_fn is not None else frozenset())

def entry_blocked(entry: Mapping[str, Any], blocked: _StrSet | None = None, *,
                  blocked_identities_fn: _BlockedFn | None = None, entry_identities_fn: _IdsFn | None = None) -> bool:
    blk = _resolve_blocked(blocked, blocked_identities_fn)
    ids = entry_identities_fn(entry) if entry_identities_fn is not None else {identity(entry["selection"])}
    return identity(entry["selection"]) in blk or ids <= blk

def router_entry(list_name: str, *, entries_fn: _EntriesFn) -> Row | None:
    return next((e for e in entries_fn(list_name) if is_router(e)), None)

def router_covers(list_name: str, selection: Any, *, router_entry_fn: Callable[[str], Row | None], entry_identities_fn: _IdsFn) -> Row | None:
    entry = router_entry_fn(list_name)
    return entry if entry is not None and isinstance(selection, dict) and identity(selection) in entry_identities_fn(entry) else None

def selection_identities(selection: Any, list_name: str = "build", *,
                         find_fn: Callable[[Any, tuple[str, ...]], Row | None], entry_identities_fn: _IdsFn) -> set[str]:
    entry = find_fn(selection, (list_name,))
    return set(entry_identities_fn(entry)) if entry is not None else {identity(selection)}

def in_order(list_name: str, preferred: str | None = None, task_type: str | None = None, table: Mapping[str, Sequence[Row]] | None = None, *,
             entries_fn: Callable[[str, Mapping[str, Sequence[Row]] | None], Sequence[Row]] | None = None) -> list[Row]:
    source = entries_fn(list_name, table) if entries_fn is not None else (table or {})[list_name]
    listed = [e for e in source if e["id"] == preferred or task_type is None or "only" not in e or task_type in e["only"]]
    return sorted(listed, key=lambda e: 0 if e["id"] == preferred else (1 if task_type in e.get("leads", ()) else 2))

def load_of(entry: Mapping[str, Any], active_counts: Mapping[str, Any] | None, *, entry_identities_fn: Callable[[Mapping[str, Any]], Iterable[str]] | None = None) -> int:
    if not active_counts: return 0
    keys = set(entry_identities_fn(entry) if entry_identities_fn is not None else ()) | {identity(entry["selection"])}
    if is_router(entry):
        instance = entry["selection"]["instanceId"]
        keys |= {f"{instance}:{chain}" for chain in entry.get("chains") or {}}
    return sum(c for k in keys for c in (active_counts.get(k, 0),) if isinstance(c, int) and not isinstance(c, bool) and c > 0)

def first_available(list_name: str, preferred: str | None = None, blocked: _StrSet | None = None, task_type: str | None = None,
                    active_counts: Mapping[str, Any] | None = None, allow: Callable[[Row], Any] | None = None, *,
                    blocked_identities_fn: _BlockedFn | None = None, in_order_fn: Callable[[str, str | None, str | None], Sequence[Row]],
                    entry_blocked_fn: Callable[[Row, _StrSet], bool] | None = None, load_of_fn: Callable[[Row, Mapping[str, Any] | None], int] | None = None) -> Row | None:
    blk, is_blk = _resolve_blocked(blocked, blocked_identities_fn), entry_blocked_fn or (lambda e, b: identity(e["selection"]) in b)
    unblocked = [e for e in in_order_fn(list_name, preferred, task_type) if not is_blk(e, blk) and (allow is None or allow(e))]
    if not unblocked: return None
    if not active_counts or (preferred is not None and unblocked[0]["id"] == preferred): return unblocked[0]
    get_load = load_of_fn or load_of
    def score(item: tuple[int, Row]) -> tuple[bool, float, int]:
        rank, entry = item
        load, cap = get_load(entry, active_counts), entry.get("maxConcurrent")
        return (cap is not None and load >= cap, (load / cap) if cap else float(load), rank)
    return min(enumerate(unblocked), key=score)[1]

def find(selection: Any, list_names: Iterable[str] = LISTS, *, entries_fn: _EntriesFn) -> Row | None:
    wanted, chain = identity(selection), router_route(selection) if isinstance(selection, dict) else None
    for name in list_names:
        for entry in entries_fn(name):
            if identity(entry["selection"]) == wanted or (chain is not None and is_router(entry) and chain in (entry.get("chains") or {})):
                return entry
    return None

def vendor_of(model: Any, *, find_fn: Callable[[Any], Row | None], entries_fn: _EntriesFn,
              vendor_prefixes: Sequence[tuple[str, str]] = (), list_names: Iterable[str] = LISTS) -> str | None:
    if isinstance(model, dict):
        entry = find_fn(model)
        return str(entry["vendor"]) if entry else None
    name = str(model or "").split("/")[-1].split(":")[0]
    for list_name in list_names:
        for entry in entries_fn(list_name):
            if entry["selection"]["model"].split("/")[-1] == name: return str(entry["vendor"])
    lowered = name.lower()
    return next((vendor for prefix, vendor in vendor_prefixes if lowered.startswith(prefix)), None)

def reviewers(builder_models: Iterable[Any] = (), preferred: str | None = None, blocked: _StrSet | None = None,
              key: Any = None, exclude_vendors: Iterable[str | None] = (), *, blocked_identities_fn: _BlockedFn | None = None,
              vendor_of_fn: Callable[[Any], str | None], in_order_fn: Callable[[str, str | None], Sequence[Row]]) -> list[Row]:
    del key
    blk, vendors = _resolve_blocked(blocked, blocked_identities_fn), ({vendor_of_fn(m) for m in builder_models} | set(exclude_vendors)) - {None}
    return [e for e in in_order_fn("review", preferred) if e["vendor"] not in vendors and identity(e["selection"]) not in blk]

def distinct_vendor_reviewers(builder_models: Iterable[Any] = (), blocked: _StrSet | None = None, key: Any = None,
                              exclude_vendors: Iterable[str | None] = (), *, reviewers_fn: Callable[..., Sequence[Row]]) -> list[Row]:
    seen: set[str] = set()
    picked: list[Row] = []
    for entry in reviewers_fn(builder_models, blocked=blocked, key=key, exclude_vendors=exclude_vendors):
        vendor = str(entry["vendor"])
        if vendor not in seen: seen.add(vendor); picked.append(entry)
    return picked

def first_other(list_name: str, own_model: Any = None, *, entries_fn: _EntriesFn,
                blocked_identities_fn: _BlockedFn | None = None, entry_blocked_fn: Callable[[Row, _StrSet], bool] | None = None) -> Row | None:
    own, blk = str(own_model or "").split("/")[-1], _resolve_blocked(None, blocked_identities_fn)
    is_blk = entry_blocked_fn or (lambda e, b: identity(e["selection"]) in b)
    return next((e for e in entries_fn(list_name) if e["selection"]["model"].split("/")[-1] != own and not is_blk(e, blk)), None)

def measured_pick(list_name: str, stats: Mapping[str, Mapping[str, Any]] | None = None, *, load_fn: Callable[[], Mapping[str, Any]],
                  blocked_identities_fn: _BlockedFn | None = None, first_available_fn: Callable[..., Row | None],
                  entries_fn: _EntriesFn, entry_blocked_fn: Callable[[Row, _StrSet], bool] | None = None) -> tuple[Row | None, str]:
    rule = load_fn().get("measured") or {}
    scores, blk = rule.get("stats", {}) if stats is None else stats, _resolve_blocked(None, blocked_identities_fn)
    is_blk = entry_blocked_fn or (lambda e, b: identity(e["selection"]) in b)
    default = first_available_fn(list_name, blocked=blk)
    listed = {e["id"]: e for e in entries_fn(list_name) if not is_blk(e, blk)}
    scored = {i: s for i, s in scores.items() if i in listed and s.get("pass_rate") is not None}
    if not scored: return default, f"unsure: no measured model is in the {list_name} list, default stays"
    best, floor = max(s["pass_rate"] for s in scored.values()), rule.get("floor", 0.5)
    if best < floor: return default, f"unsure: best pass rate {best:.2f} is under the floor {floor}, default stays"
    near = {i: s for i, s in scored.items() if best - s["pass_rate"] <= rule.get("noise", 0.1)}
    for key in ("cost_per_solved", "tokens_per_solved", "turns_per_solved"):
        if all(s.get(key) is not None for s in near.values()):
            pick = min(near, key=lambda i: near[i][key])
            return listed[pick], f"measured: {pick} has the lowest {key} ({near[pick][key]:.4g}) among {len(near)} within noise of the best pass rate {best:.2f}"
    return default, "unsure: the models within noise share no cost, token or turn figure, default stays"

def refusal_response(failure: Any, now: float) -> tuple[dict[str, Any], int | None, float | None]:
    try: reply = json.loads(failure) if isinstance(failure, str) else failure
    except ValueError: return {"error": failure}, None, None
    if isinstance(reply, str): return {"error": reply}, None, None
    if not isinstance(reply, dict): return {}, None, None
    payload = reply if "error" in reply or "thread" in reply else {"error": reply}
    error = reply.get("error")
    parts = (reply, error if isinstance(error, dict) else {})
    status = next((int(c) for p in parts for k in ("statusCode", "status", "code") for c in (str(p.get(k)),) if re.fullmatch(r"[1-5][0-9]{2}", c)), None)
    if status != 429: return payload, status, None
    headers = reply.get("headers") or (error.get("headers") if isinstance(error, dict) else None)
    if not isinstance(headers, dict): return payload, status, None
    headers = {key.lower(): value for key, value in headers.items() if isinstance(key, str)}
    retry: Any = headers.get("retry-after")
    if isinstance(retry, str) and "," in retry:
        try:
            stamp = parsedate_to_datetime(retry)
            retry = stamp.timestamp() - now if stamp.tzinfo is not None else None
        except (ValueError, OverflowError, OSError): retry = None
    for value, offset in ((retry, now), (headers.get("x-ratelimit-reset"), 0)):
        if isinstance(value, bool) or value is None: continue
        try:
            reset = offset + float(value)
            datetime.fromtimestamp(reset, timezone.utc)
        except (TypeError, ValueError, OverflowError, OSError): continue
        if reset > now: return payload, status, reset
    return payload, status, None

def provider_load(provider: Any, active_counts: Mapping[str, Any] | None) -> Any:
    return sum(count for key, count in (active_counts or {}).items() if key.partition(":")[0] == provider)

def number(value: Any) -> int | float:
    return value if type(value) in (int, float) and isinstance(value, (int, float)) and 0 <= value < float("inf") else 0

_SelFn = Callable[[Mapping[str, Any], Optional[str]], Mapping[str, Any]]
_LoadFn = Callable[[Mapping[str, Any], Optional[Mapping[str, Any]]], int]
_Stats = Mapping[tuple[Optional[str], str], Sequence[Union[int, float]]]
_ChooseFn = Callable[..., Optional[Row]]
def route_evidence(task_type: str, rows: Iterable[Any], now: float, *, runner: Any = None,
                   first_run_checkpoints_fn: Callable[[Any, float, int], Iterable[tuple[list[int | float], Any, Any, Any, Any, Any]]] | None = None,
                   same_checkpoint_head_fn: Callable[[Any, Any, Any, float], Any] | None = None,
                   monotonic_fn: Callable[[], float] = time.monotonic) -> tuple[dict[str, int | float], set[str], defaultdict[tuple[str | None, str], list[int | float]]]:
    completions: list[Row] = []; capacity: dict[str, int | float] = {}; resets: set[str] = set()
    starts: dict[Any, Row] = {}; verdicts: dict[str, Any] = {}; results: list[Row] = []
    for row in rows:
        data = row.get("data") or {} if isinstance(row, dict) else None
        if not isinstance(row, dict) or not isinstance(data, dict): continue
        event, attempt, provider = row.get("event"), row.get("attempt"), data.get("provider") or row.get("provider")
        if isinstance(provider, str) and (row.get("kind") == "reset" and number(row.get("at")) > now or event == "provider_exhausted" and number(data.get("reset_at")) > now):
            resets.add(provider)
        if runner is not None and event == "job_ended" and isinstance(row.get("data"), dict): completions.append(row)
        if event == "route_observed" and isinstance(provider, str) and (demand := number(data.get("demand"))):
            previous = capacity.get(provider, demand)
            capacity[provider] = max(previous, demand) if data.get("success") else max(1, min(previous, demand - 1))
        elif event == "attempt_started" and isinstance(attempt, str): starts[attempt] = row
        elif event in ("route_result", "attempt_ended"): results.append(row)
        elif event == "gate_queued" and isinstance(row.get("model"), str):
            starts[tuple(str(row.get(field)) for field in ("repo", "pr", "head"))] = row
        elif event == "gate_verdict":
            queued = starts.get(tuple(str(row.get(field)) for field in ("repo", "pr", "head")))
            if queued and task_type == "review":
                results.append({**queued, "data": {"verified": True, "seconds": number(row.get("ts")) - number(queued.get("ts"))}})
            if isinstance(row.get("thread"), str): verdicts[row["thread"]] = data.get("verdict")
            for model in data.get("builder_models") or [data.get("builder_model")]:
                if isinstance(model, str): results.append({"model": model, "kind": "build", "data": {"verified": data.get("verdict") == "PASS"}})
    stats: defaultdict[tuple[str | None, str], list[int | float]] = defaultdict(lambda: [0, 0, 0, 0, 0, 0])
    build_attempts: defaultdict[str, list[tuple[int | float, int | float, list[int | float]]]] = defaultdict(list)
    observations: list[Row] = []; aggregates: list[list[int | float]] = []
    for row in results:
        attempt_id = row.get("attempt")
        start = (starts.get(attempt_id) if isinstance(attempt_id, str) else None) or row
        data, fields = row.get("data") or {}, start.get("data") or {}
        kind, model = fields.get("taskType") or start.get("kind"), start.get("model")
        if (kind != task_type and not (task_type == "review" and kind == "gate")) or not isinstance(model, str): continue
        provider, thread = fields.get("provider") or start.get("provider"), row.get("thread")
        stat_key: tuple[str | None, str] = (provider if isinstance(provider, str) else None, model.rsplit("/", 1)[-1])
        verdict = verdicts.get(thread) if isinstance(thread, str) else None
        passed = data.get("verified") is True or (task_type == "review" and verdict in ("PASS", "FAIL", "SPLIT"))
        aggregate = stats[stat_key]
        aggregate[0] += 1; aggregate[1] += int(passed)
        aggregate[2] += int(passed or data.get("outcome") == "completed"); aggregate[4] += number(data.get("seconds"))
        completed_attempt = start.get("event") == "attempt_started" and row.get("event") == "attempt_ended"
        checkpoint = completed_attempt and not passed and start.get("kind") == "build" and data.get("outcome") == "completed" and isinstance(thread, str) and thread
        launch, seen = number(fields.get("started", start.get("ts"))), number(row.get("ts"))
        if runner is not None:
            job, head = row.get("attempt"), start.get("head")
            receipt_key = (job, head) if completed_attempt and isinstance(job, str) and (head is None or isinstance(head, str)) else None
            observations.append(dict(handle=thread if completed_attempt and isinstance(thread, str) else None, early_candidate=checkpoint,
                                     model=model, cost_usd=data.get("cost_usd"), receipt_key=receipt_key, launched_at=launch, seen_at=seen))
            aggregates.append(aggregate)
        else:
            aggregate[3] += number(data.get("cost_usd"))
            if checkpoint and isinstance(thread, str): build_attempts[thread].append((launch, seen, aggregate))
    if runner is None and build_attempts and first_run_checkpoints_fn is not None and same_checkpoint_head_fn is not None:
        deadline = monotonic_fn() + 1
        for aggregate, path, initial, final, _, _ in first_run_checkpoints_fn(build_attempts, deadline, 180):
            if same_checkpoint_head_fn(path, initial, final, min(deadline - monotonic_fn(), 0.25)): aggregate[2] -= 1; aggregate[5] += 1
    elif runner is not None and observations:
        for index, measured in enumerate(runner.read(attempts=observations, completions=completions, timeout=1, max_seconds=180)):
            aggregate = aggregates[index]; aggregate[3] += number(measured["cost_usd"])
            if observations[index]["early_candidate"] and measured["head_before"] is not None and measured["head_before"] == measured["head_after"] and measured["seconds"] < 180:
                aggregate[2] -= 1; aggregate[5] += 1
    return capacity, resets, stats
def score_route_candidate(entry: Mapping[str, Any], task_type: str, capacity: Mapping[str, Any], stats: _Stats, *,
                          active_counts: Mapping[str, Any] | None = None, explanation: dict[str, Any] | None = None,
                          selection_for_fn: _SelFn = selection_for, load_of_fn: _LoadFn = load_of,
                          provider_load_fn: Callable[[Any, Mapping[str, Any] | None], Any] = provider_load) -> tuple[bool, float, float, float, float, float, int]:
    selection = selection_for_fn(entry, task_type)
    provider, model = selection["instanceId"], selection["model"].rsplit("/", 1)[-1]
    count, passed, succeeded, cost, seconds, early_ends = stats.get((provider, model), stats.get((None, model), (0, 0, 0, 0, 0, 0)))
    pressure: int | float = provider_load_fn(provider, active_counts) / capacity[provider] if provider in capacity else 0
    load = load_of_fn(entry, active_counts)
    if explanation is not None:
        explanation.update(provider=provider, observations=count, verified=passed, completed=succeeded, cost_usd=cost, seconds=seconds,
                           capacity=capacity.get(provider), provider_pressure=pressure, active_on_route=load, early_ends=early_ends)
    return (pressure >= 1, -(passed / cost if cost else 0), early_ends / count if count else 0,
            -(succeeded / count if count else 0), seconds / count if seconds else float("inf"), pressure, load)
def select_route(task_type: str, candidates: Iterable[Row], rows: Iterable[Any], *, blocked: Iterable[str] = (),
                 active_counts: Mapping[str, Any] | None = None, now: float | None = None, why: dict[str, Any] | None = None,
                 evidence_fn: Callable[..., tuple[Mapping[str, Any], _StrSet, _Stats]] | None = None, runner_fn: Callable[[Any], Any] | None = None,
                 now_fn: Callable[[], float] = time.time, selection_for_fn: _SelFn = selection_for, load_of_fn: _LoadFn = load_of,
                 provider_load_fn: Callable[[Any, Mapping[str, Any] | None], Any] = provider_load,
                 entry_blocked_fn: Callable[[Mapping[str, Any], _StrSet], bool] = entry_blocked, identity_fn: Callable[[Any], str] = identity) -> Row | None:
    ts, runner = now_fn() if now is None else now, runner_fn(None) if runner_fn is not None else None
    capacity, resets, stats = evidence_fn(task_type, rows, ts, runner=runner) if evidence_fn is not None else route_evidence(task_type, rows, ts, runner=runner)
    blk = set(blocked) | set(resets)
    avail = (e for e in candidates if not entry_blocked_fn(e, blk) and identity_fn(selection_for_fn(e, task_type)) not in blk and e["vendor"] not in resets and e["selection"]["instanceId"] not in resets)
    def score(entry: Row, exp: dict[str, Any] | None = None) -> tuple[bool, float, float, float, float, float, int]:
        return score_route_candidate(entry, task_type, capacity, stats, active_counts=active_counts, explanation=exp, selection_for_fn=selection_for_fn, load_of_fn=load_of_fn, provider_load_fn=provider_load_fn)
    selected = min(avail, key=score, default=None)
    if selected is not None and why is not None: score(selected, why)
    return selected
def router_shadow_enabled(settings: Any) -> bool:
    if not isinstance(settings, dict) or settings.get("routerShadow", "on") not in ("on", "off"): raise ValueError("routerShadow must be on or off")
    return settings.get("routerShadow") != "off"
def format_shadow_record(task_type: str, chosen: str, rows: Iterable[Any], *, ticket: str | None = None, request_id: str | None = None,
                         candidates: Iterable[Row], blocked: Iterable[str], active_counts: Mapping[str, Any] | None = None, now: float,
                         parse_request_id_fn: Callable[[str], Mapping[str, Any]] | None = None, choose_fn: _ChooseFn = select_route, selection_for_fn: _SelFn = selection_for) -> bytes:
    if ticket is None and request_id and parse_request_id_fn is not None:
        request = parse_request_id_fn(request_id)
        if request["ticket"] is not None: ticket = f"{request['repo']}#{request['ticket']}"
    why: dict[str, Any] = {}
    alternative = choose_fn(task_type, (e for e in candidates if selection_for_fn(e, task_type)["model"] != chosen), rows, blocked=blocked, active_counts=active_counts, now=now, why=why)
    would_pick = selection_for_fn(alternative, task_type)["model"] if alternative else None
    return (json.dumps({"ts": now, "ticket": ticket, "task_type": task_type, "chosen": chosen, "would_pick": would_pick, "why": why or {"outcome": "no eligible non-default model"}}, allow_nan=False) + "\n").encode("utf-8")
def select_reviewer(builder_vendor: Any, rows: Iterable[Any], *, candidates: Iterable[Row] | None = None, blocked: Iterable[str] = (),
                    now: float | None = None, entries_fn: Callable[[str], Iterable[Row]] | None = None, choose_fn: _ChooseFn = select_route) -> dict[str, Any] | None:
    excluded = {builder_vendor} if isinstance(builder_vendor, str) else set(builder_vendor or ())
    pool = entries_fn("review") if candidates is None and entries_fn is not None else (() if candidates is None else candidates)
    selected = choose_fn("review", (e for e in pool if e["vendor"] not in excluded), rows, blocked=blocked, now=now)
    return selected["selection"] if selected else None
def select_available(list_name: str, task_type: str, *, active_counts: Mapping[str, Any] | None = None, allow: Callable[[Row], Any] | None = None,
                     blocked: Iterable[str] | None = None, blocked_identities_fn: Callable[[], Iterable[str]] | None = None,
                     in_order_fn: Callable[..., Iterable[Row]], signals_fn: Callable[[], Iterable[Any]], choose_fn: _ChooseFn = select_route) -> Row | None:
    blk = blocked_identities_fn() if blocked is None and blocked_identities_fn is not None else (() if blocked is None else blocked)
    return choose_fn(task_type, (e for e in in_order_fn(list_name, task_type=task_type) if allow is None or allow(e)), signals_fn(), blocked=blk, active_counts=active_counts)
def select_after_refusal(selection: Any, task_type: str, list_name: str, *, active_counts: Mapping[str, Any] | None, allow: Callable[[Row], Any] | None,
                         selection_identities_fn: Callable[[Any, str], _StrSet], blocked_identities_fn: Callable[..., _StrSet], available_fn: _ChooseFn) -> Row | None:
    return available_fn(list_name, task_type, active_counts=active_counts, allow=allow, blocked=set(blocked_identities_fn(table=None)) | set(selection_identities_fn(selection, list_name)))

def place(job: Mapping[str, Any], manifests: Mapping[str, Mapping[str, Any]], *, live_local: Any, slots: Any, load: Any,
          cpus: int | float, local_repos: Iterable[str] = (), rows: Iterable[Any] | None = None,
          active_counts: Mapping[str, Any] | None = None, now: float | None = None,
          signals_fn: Callable[[], Iterable[Any]] | None = None,
          evidence_fn: Callable[[str, Iterable[Any], float], tuple[Mapping[str, Any], AbstractSet[str], Any]] | None = None,
          now_fn: Callable[[], float] = time.time) -> tuple[str | None, str]:
    ios = job.get("platform") == "ios"
    pins = {name.casefold().rstrip("/").rsplit("/", 1)[-1] for name in local_repos}
    pinned = pins.intersection(name.casefold().rstrip("/").rsplit("/", 1)[-1] for name in job.get("identities", ()) if isinstance(name, str) and name)
    required, preferred, local_only = set(job.get("enforces", ())), "local", True
    if ios: preferred, local_only, reason = "remote", False, "iOS requires the M1 runner"
    elif pinned: reason = "local repository"
    elif type(slots) is not int or slots <= 0: reason = "slots unread"
    elif type(load) not in (int, float) or not 0 <= load < float("inf"): reason = "load unread"
    elif type(live_local) is not int or live_local < 0: reason = "live unread"
    else:
        local_only, limit = False, 0.75 * cpus
        preferred = "remote" if live_local >= slots or load >= limit else "local"
        reason = f"load {load:.1f}" if load >= limit else f"{live_local}/{slots} slots, load {load:.1f}"
    candidates = [(name, m) for name, m in manifests.items()
                  if m["workspace"] in (("local",) if local_only else ("local", "remote"))
                  and (not ios or (m["workspace"] == "remote" and m.get("provider") == "m1"))
                  and all(m.get(k) == v for k, v in job.get("requires", {}).items()) and required.issubset(m.get("enforces", ()))]
    if not candidates: return None, "no compatible runner"
    if ios: return candidates[0][0], reason
    if rows is None:
        try: rows = signals_fn() if signals_fn is not None and any(m.get("provider") for _, m in candidates) else ()
        except (OSError, ValueError, RecursionError): rows = ()
    cap_rows = (r for r in rows if isinstance(r, dict) and (r.get("kind") == "reset" or r.get("event") in ("provider_exhausted", "route_observed")))
    ts = now_fn() if now is None else now
    capacity: Mapping[str, Any]
    resets: AbstractSet[str]
    capacity, resets = evidence_fn("placement", cap_rows, ts)[:2] if evidence_fn is not None else route_evidence("placement", cap_rows, ts)[:2]
    def score(item: tuple[str, Mapping[str, Any]]) -> tuple[bool, bool, bool, float]:
        provider = item[1].get("provider")
        pressure = float(provider_load(provider, active_counts) / capacity[provider]) if isinstance(provider, str) and provider in capacity else 0.0
        return isinstance(provider, str) and provider in resets, pressure >= 1, item[1]["workspace"] != preferred, pressure
    chosen, manifest = min(candidates, key=score)
    if manifest["workspace"] != preferred and any(m["workspace"] == preferred for _, m in candidates): reason = "learned provider pressure"
    return chosen, reason

def gate_model(builder_models: Iterable[Any], *, table: Mapping[str, Sequence[Row]] | None, candidates: Sequence[Row] | None,
               rows: Iterable[Any], blocked: AbstractSet[str], exclude_vendors: Iterable[str], now: float | None,
               reviewer_fn: Callable[..., Any], vendor_prefixes: Sequence[tuple[str, str]] = (), list_names: Iterable[str] = LISTS) -> Any:
    builder_vendors: set[str] = set()
    named_vendors: dict[str, str] = {}
    for group in list_names:
        for entry in (table or {}).get(group, ()):
            named_vendors.setdefault(entry["selection"]["model"].rsplit("/", 1)[-1], entry["vendor"])
    for selection in builder_models:
        model = selection.get("model") if isinstance(selection, dict) else selection
        name = str(model or "").rsplit("/", 1)[-1].split(":")[0]
        vendor = named_vendors.get(name) or next((v for p, v in vendor_prefixes if name.lower().startswith(p)), None)
        if vendor: builder_vendors.add(vendor)
    excluded = set(exclude_vendors)
    return (reviewer_fn(builder_vendors | excluded, rows, candidates=candidates, blocked=blocked, now=now)
            or (excluded and reviewer_fn(builder_vendors, rows, candidates=candidates, blocked=blocked, now=now)) or None)

def rebalance_launch_args(args: Mapping[str, Any], *, entry: Mapping[str, Any] | None, blocked: AbstractSet[str],
                          refused: Collection[str], unsupported: Any, after_refusal: Any,
                          identity_fn: Callable[[Any], str] = identity,
                          entry_blocked_fn: Callable[[Mapping[str, Any], Any], bool] = entry_blocked) -> Literal["blocked", "unsupported", "keep", "replace", "reuse"]:
    selection = args.get("modelSelection")
    if selection:
        ident = identity_fn(selection)
        sel_blocked = (ident in blocked or (entry is not None and entry_blocked_fn(entry, blocked))
                       or ident in refused or (entry is not None and bool(refused) and entry_blocked_fn(entry, refused)))
        if not (after_refusal and (sel_blocked or unsupported)):
            return "blocked" if sel_blocked else ("unsupported" if unsupported else "keep")
    return "replace" if after_refusal else "reuse"

COOLDOWN_BASE_SECONDS, COOLDOWN_MAX_SECONDS, MANUAL_BLOCK_SECONDS = 180, 900, 6 * 3600
FRACTION = re.compile(r"\.(\d+)")
_ExpFn = Callable[[Any, float], float]
def _finite_number(value: Any) -> float | None:
    if not isinstance(value, (int, float)) or isinstance(value, bool): return None
    try: num = float(value)
    except OverflowError: return None
    return num if math.isfinite(num) else None
def _cooldown_delay(strikes: int, base_seconds: float, max_seconds: float) -> float: return min(max_seconds, base_seconds * (1 << min(max(0, int(strikes) - 1), 6)))
def moment(value: Any) -> float | None:
    if not isinstance(value, str) or not value: return None
    text = FRACTION.sub(lambda m: "." + (m.group(1) + "000000")[:6], value[:-1] + "+00:00" if value.endswith("Z") else value, count=1)
    try: stamp = datetime.fromisoformat(text)
    except ValueError: return None
    return (stamp.replace(tzinfo=timezone.utc) if stamp.tzinfo is None else stamp).timestamp()
def _raw_expiry(entry: Any) -> float:
    if not isinstance(entry, dict): return math.inf
    val = _finite_number(entry["expires_at"]) if "expires_at" in entry else moment(entry.get("until"))
    return math.inf if val is None else val
def _file_anchor(path: str | Path, now: float) -> float:
    try: return min(os.path.getmtime(path), now)
    except OSError: return now
def blocked_at(entry: Any) -> int | float: return value if isinstance(entry, dict) and isinstance(value := entry.get("blocked_at"), (int, float)) and not isinstance(value, bool) else 0
def expiry(entry: Any, now: float | None = None, *, manual_seconds: int | float = MANUAL_BLOCK_SECONDS, now_fn: Callable[[], float] | None = None) -> float:
    exp, started = _raw_expiry(entry), _finite_number(entry.get("blocked_at")) if isinstance(entry, dict) else None
    base = started if started and started > 0 else ((now_fn() if now_fn is not None else time.time()) if now is None else now)
    return exp if exp != math.inf else base + manual_seconds
def _norm_blocked(blocked: Mapping[str, Any], now: float, anchor: float, *, expiry_fn: _ExpFn = expiry, on_drop: Callable[[str], Any] | None = None) -> dict[str, Any]:
    if on_drop is not None: [on_drop(k) for k, v in sorted(blocked.items()) if expiry_fn(v, anchor) <= now]
    return {k: ({**(v if isinstance(v, dict) else {}), "expires_at": expiry_fn(v, anchor)} if _raw_expiry(v) == math.inf else v) for k, v in blocked.items() if expiry_fn(v, anchor) > now}
def ended_cooldown(entry: Any, now: float, *, expiry_fn: Callable[[Any], float] = expiry) -> bool: return isinstance(entry, dict) and bool(entry.get("cooldown")) and expiry_fn(entry) <= now
def builder_evidence(thread: Mapping[str, Any], runs: Sequence[Any], *, read_chain: Callable[[Any], Sequence[str] | None] | None = None,
                     excluded_tokens: Iterable[str] = (), instance_aliases: Mapping[str, str] | None = None) -> list[str]:
    if runs and (executed := _executed_models(runs[0])): return executed
    instance, stored = thread.get("providerInstanceId"), thread.get("model")
    if instance == ROUTER_INSTANCE or (isinstance(stored, str) and stored.startswith(ROUTE_PREFIX)):
        chain, tokens = (list(read_chain(stored) or ()) if read_chain is not None else []), tuple(t.lower() for t in excluded_tokens)
        return [] if any(t in m.lower() for m in chain for t in tokens) else chain
    if not nonempty_string(stored) or not instance: return []
    return [(instance_aliases or {}).get(instance) or str(stored)]
def entry_identities(entry: Mapping[str, Any], *, chain_identity_fn: Callable[[str], str] | None = None) -> set[str]: return {chain_identity_fn(m) for m in chain_models(entry)} if is_router(entry) and chain_identity_fn is not None else {identity(entry["selection"])}
def known_identities(table: Mapping[str, Sequence[Row]] | None = None, *, load_fn: Callable[[], Mapping[str, Sequence[Row]]] | None = None,
                     entry_identities_fn: _IdsFn | None = None, exclude_key_fn: Callable[[str], Any] | None = None, list_names: Iterable[str] = LISTS) -> set[str]:
    known: set[str] = set()
    catalog, ids_fn = (load_fn() if load_fn is not None else {}) if table is None else table, entry_identities_fn or entry_identities
    for name in list_names:
        for entry in catalog[name]:
            known |= set(ids_fn(entry)) | {identity(entry["selection"])}
            if is_router(entry): known |= {f"{entry['selection']['instanceId']}:{c}" for c in entry.get("chains") or {}}
    return {k for k in known if exclude_key_fn is None or not exclude_key_fn(k)}
def selection_of(key: str, *, entries_fn: _EntriesFn, chain_identity_fn: Callable[[str], str] | None = None,
                 chain_instance: str | None = None, list_names: Iterable[str] = LISTS) -> dict[str, Any]:
    for name in list_names:
        for entry in entries_fn(name):
            if identity(entry["selection"]) == key: return dict(entry["selection"]) if not isinstance(entry["selection"], dict) else entry["selection"]
            if is_router(entry) and chain_identity_fn is not None and chain_instance is not None:
                for model in chain_models(entry):
                    if chain_identity_fn(model) == key: return {"instanceId": chain_instance, "model": model}
    instance, _, model = key.partition(":")
    return {"instanceId": instance, "model": model}
def stale_blocks(blocked: Mapping[str, Any], known: _StrSet, max_age_seconds: float, now: float, anchor: float, *, expiry_fn: _ExpFn = expiry) -> list[str]:
    return [key for key in sorted(set(blocked) & set(known))
            if _raw_expiry(blocked[key]) != math.inf and (not isinstance(blocked[key], dict) or blocked[key].get("by") != "manual")
            and expiry_fn(blocked[key], anchor) > now and now - blocked_at(blocked[key]) > max_age_seconds]
def due_cooldown_probes(blocked: Mapping[str, Any], known: _StrSet, now: float, anchor: float, *, expiry_fn: _ExpFn = expiry) -> list[str]:
    return [key for key in sorted(set(blocked) & set(known))
            if isinstance(blocked[key], dict) and blocked[key].get("cooldown") and expiry_fn(blocked[key], anchor) > now
            and (probe := _finite_number(blocked[key].get("probe_after"))) is not None and probe <= now]
def is_blocked(selection: Any, blocked: _StrSet | None = None, *, blocked_identities_fn: _BlockedFn | None = None) -> bool: return identity(selection) in _resolve_blocked(blocked, blocked_identities_fn)
def plan_block_entry(blocked: Mapping[str, Any], key: str, expires_at: float, now: float, anchor: float, *,
                     cooldown: bool = False, manual: bool = False, reason: Any = None, expiry_fn: _ExpFn = expiry) -> Row | None:
    if expires_at <= now or (key in blocked and expiry_fn(blocked[key], anchor) >= expires_at): return None
    existing = blocked.get(key)
    entry: Row = {**(existing if isinstance(existing, dict) else {}), "expires_at": expires_at, "blocked_at": now}
    entry.pop("cooldown", None)
    if cooldown: entry["cooldown"] = True
    if manual: entry["by"] = "manual"
    if reason: entry["reason"] = str(reason)
    return entry
def plan_cooldown_entry(blocked: Mapping[str, Any], key: str, now: float, anchor: float, base: float, cap: float, *,
                        reason: Any = None, force_escalate: bool = False, expiry_fn: _ExpFn = expiry) -> tuple[Row | None, float | None]:
    existing = blocked.get(key)
    if key in blocked:
        if not (isinstance(existing, dict) and existing.get("cooldown")): return None, None
        prev_probe, prev_strikes = _finite_number(existing.get("probe_after")), existing.get("strikes")
        if prev_probe is not None and prev_probe > now and not force_escalate: return None, max(0.0, prev_probe - now)
        base_strikes = prev_strikes if isinstance(prev_strikes, int) and not isinstance(prev_strikes, bool) and prev_strikes >= 1 else 1
        strikes = base_strikes + 1 if prev_probe is not None else 1
    else: strikes = 1
    delay = _cooldown_delay(strikes, base, cap); expires_at = now + max(delay * 2, cap)
    if isinstance(existing, dict) and expiry_fn(existing, anchor) > max(now, expires_at): expires_at = expiry_fn(existing, anchor)
    entry: Row = {**(existing if isinstance(existing, dict) else {}), "cooldown": True, "strikes": strikes, "blocked_at": now, "probe_after": now + delay, "expires_at": expires_at}
    if reason: entry["reason"] = str(reason)
    return entry, delay
def provider_spec(entry: Mapping[str, Any], providers: Mapping[str, str], *, exclude_fn: Callable[[Any], Any] | None = None) -> str | None:
    sel, model = entry["selection"], str(entry["selection"]["model"])
    if "/" in model: return None if exclude_fn is not None and exclude_fn(sel) else model
    return f"{p}/{model}" if (p := providers.get(sel["instanceId"])) else None
def route_specs(list_name: str, task_type: str | None = None, *, in_order_fn: Callable[..., Sequence[Row]],
                spec_fn: Callable[[Row], str | None], exclude_fn: Callable[[Any], Any] | None = None) -> list[str]:
    specs: list[str] = []
    for entry in in_order_fn(list_name, task_type=task_type):
        if is_router(entry): specs += [m for m in (entry.get("chains") or {}).get(chain_of(entry, task_type), []) if exclude_fn is None or not exclude_fn(m)]
        elif (spec := spec_fn(entry)): specs.append(spec)
    return specs
def route_identities(list_name: str, *, entries_fn: _EntriesFn, spec_fn: Callable[[Row], str | None],
                     chain_identity_fn: Callable[[str], str], exclude_fn: Callable[[Any], Any] | None = None) -> dict[str, str]:
    identities: dict[str, str] = {}
    for entry in entries_fn(list_name):
        if is_router(entry):
            for model in chain_models(entry):
                if exclude_fn is None or not exclude_fn(model): identities[model] = chain_identity_fn(model)
        elif (spec := spec_fn(entry)): identities[spec] = identity(entry["selection"])
    return identities
