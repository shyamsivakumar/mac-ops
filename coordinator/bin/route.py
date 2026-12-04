import fcntl
import json
import os
import re
import stat
import subprocess as subprocess
import sys
import time
from collections import defaultdict
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path

import journal
import models
import quota
from orb_dispatch import checkpoint_heads, first_run_matches as _first_run_checkpoints, live_runner


def refusal_response(failure, now):
    try:
        reply = json.loads(failure) if isinstance(failure, str) else failure
    except ValueError:
        return {"error": failure}, None, None
    if isinstance(reply, str):
        return {"error": reply}, None, None
    if not isinstance(reply, dict):
        return {}, None, None
    payload = reply if "error" in reply or "thread" in reply else {"error": reply}
    error = reply.get("error")
    parts = (reply, error if isinstance(error, dict) else {})
    codes = [str(part.get(key)) for part in parts for key in ("statusCode", "status", "code")]
    status = next((int(code) for code in codes if re.fullmatch(r"[1-5][0-9]{2}", code)), None)
    if status != 429:
        return payload, status, None
    headers = reply.get("headers") or (error.get("headers") if isinstance(error, dict) else None)
    if not isinstance(headers, dict):
        return payload, status, None
    headers = {key.lower(): value for key, value in headers.items() if isinstance(key, str)}
    retry = headers.get("retry-after")
    if isinstance(retry, str) and "," in retry:
        try:
            stamp = parsedate_to_datetime(retry)
            retry = stamp.timestamp() - now if stamp.tzinfo is not None else None
        except (ValueError, OverflowError, OSError):
            retry = None
    for value, offset in ((retry, now), (headers.get("x-ratelimit-reset"), 0)):
        if isinstance(value, bool):
            continue
        try:
            reset = offset + float(value)
            datetime.fromtimestamp(reset, timezone.utc)
        except (TypeError, ValueError, OverflowError, OSError):
            continue
        if reset > now:
            return payload, status, reset
    return payload, status, None


def signals():
    try:
        quota_rows, _ = quota.read_rows(quota.quota_path())
    except (OSError, ValueError):
        quota_rows = []
    return [*journal.recent_rows(), *quota_rows]


def provider_load(provider, active_counts):
    return sum(count for key, count in (active_counts or {}).items() if key.partition(":")[0] == provider)


def number(value):
    return value if type(value) in (int, float) and 0 <= value < float("inf") else 0


def _same_checkpoint_head(path, initial, final, timeout):
    before, after = checkpoint_heads(path, initial, final, timeout)
    return before is not None and before == after


def evidence(task_type, rows, now, *, runner=None):
    completions = []
    capacity, resets, starts, verdicts, results = {}, set(), {}, {}, []
    for row in rows:
        if not isinstance(row, dict):
            continue
        data = row.get("data") or {}
        if not isinstance(data, dict):
            continue
        event, attempt = row.get("event"), row.get("attempt")
        provider = data.get("provider") or row.get("provider")
        if (row.get("kind") == "reset" and number(row.get("at")) > now
                or event == "provider_exhausted" and number(data.get("reset_at")) > now):
            if isinstance(provider, str):
                resets.add(provider)
        if runner is not None and event == "job_ended" and isinstance(row.get("data"), dict):
            completions.append(row)
        if event == "route_observed" and isinstance(provider, str) and (demand := number(data.get("demand"))):
            previous = capacity.get(provider, demand)
            capacity[provider] = max(previous, demand) if data.get("success") else max(1, min(previous, demand - 1))
        elif event == "attempt_started" and isinstance(attempt, str):
            starts[attempt] = row
        elif event in ("route_result", "attempt_ended"):
            results.append(row)
        elif event == "gate_queued" and isinstance(row.get("model"), str):
            starts[tuple(str(row.get(field)) for field in ("repo", "pr", "head"))] = row
        elif event == "gate_verdict":
            queued = starts.get(tuple(str(row.get(field)) for field in ("repo", "pr", "head")))
            if queued and task_type == "review":
                results.append({**queued, "data": {"verified": True, "seconds": number(row.get("ts")) - number(queued.get("ts"))}})
            if isinstance(row.get("thread"), str):
                verdicts[row["thread"]] = data.get("verdict")
            for model in data.get("builder_models") or [data.get("builder_model")]:
                if isinstance(model, str):
                    results.append({"model": model, "kind": "build", "data": {"verified": data.get("verdict") == "PASS"}})
    stats = defaultdict(lambda: [0, 0, 0, 0, 0, 0])
    build_attempts = defaultdict(list)
    observations, aggregates = [], []
    for row in results:
        start = starts.get(row.get("attempt") if isinstance(row.get("attempt"), str) else None) or row
        data, fields = row.get("data") or {}, start.get("data") or {}
        kind = fields.get("taskType") or start.get("kind")
        if kind != task_type and not (task_type == "review" and kind == "gate"):
            continue
        model = start.get("model")
        if not isinstance(model, str):
            continue
        provider = fields.get("provider") or start.get("provider")
        key = (provider if isinstance(provider, str) else None, model.rsplit("/", 1)[-1])
        verdict = verdicts.get(row.get("thread")) if isinstance(row.get("thread"), str) else None
        passed = data.get("verified") is True or (task_type == "review" and verdict in ("PASS", "FAIL", "SPLIT"))
        aggregate = stats[key]
        aggregate[0] += 1
        aggregate[1] += int(passed)
        aggregate[2] += int(passed or data.get("outcome") == "completed")
        aggregate[4] += number(data.get("seconds"))
        thread = row.get("thread")
        completed_attempt = start.get("event") == "attempt_started" and row.get("event") == "attempt_ended"
        checkpoint = (completed_attempt and not passed and start.get("kind") == "build"
                      and data.get("outcome") == "completed" and isinstance(thread, str) and thread)
        launch, seen = number(fields.get("started", start.get("ts"))), number(row.get("ts"))
        if runner is not None:
            job, head = row.get("attempt"), start.get("head")
            key = (job, head) if completed_attempt and isinstance(job, str) and (head is None or isinstance(head, str)) else None
            observations.append(dict(handle=thread if completed_attempt and isinstance(thread, str) else None,
                                     early_candidate=checkpoint, model=model, cost_usd=data.get("cost_usd"),
                                     receipt_key=key, launched_at=launch, seen_at=seen))
            aggregates.append(aggregate)
        else:
            aggregate[3] += number(data.get("cost_usd"))
            if checkpoint:
                build_attempts[thread].append((launch, seen, aggregate))
    if runner is None and build_attempts:
        deadline = time.monotonic() + 1
        for aggregate, path, initial, final, _, _ in _first_run_checkpoints(build_attempts, deadline, 180):
            if _same_checkpoint_head(path, initial, final, min(deadline - time.monotonic(), 0.25)):
                aggregate[2] -= 1
                aggregate[5] += 1
    elif runner is not None and observations:
        for index, measured in enumerate(runner.read(attempts=observations, completions=completions, timeout=1, max_seconds=180)):
            aggregate = aggregates[index]
            aggregate[3] += number(measured["cost_usd"])
            if (observations[index]["early_candidate"] and measured["head_before"] is not None
                    and measured["head_before"] == measured["head_after"] and measured["seconds"] < 180):
                aggregate[2] -= 1
                aggregate[5] += 1
    return capacity, resets, stats


def place(job, manifests, *, live_local, slots, load, cpus, local_repos=(), rows=None, active_counts=None, now=None):
    ios = job.get("platform") == "ios"
    pins = {name.casefold().rstrip("/").rsplit("/", 1)[-1] for name in local_repos}
    pinned = pins.intersection(name.casefold().rstrip("/").rsplit("/", 1)[-1]
                               for name in job.get("identities", ()) if isinstance(name, str) and name)
    required = set(job.get("enforces", ()))
    preferred = "local"
    local_only = True
    if ios:
        preferred, local_only, reason = "remote", False, "iOS requires the M1 runner"
    elif pinned:
        reason = "local repository"
    elif type(slots) is not int or slots <= 0:
        reason = "slots unread"
    elif type(load) not in (int, float) or not 0 <= load < float("inf"):
        reason = "load unread"
    elif type(live_local) is not int or live_local < 0:
        reason = "live unread"
    else:
        local_only = False
        limit = 0.75 * cpus
        preferred = "remote" if live_local >= slots or load >= limit else "local"
        reason = f"load {load:.1f}" if load >= limit else f"{live_local}/{slots} slots, load {load:.1f}"
    candidates = [(name, manifest) for name, manifest in manifests.items()
                  if manifest["workspace"] in (("local",) if local_only else ("local", "remote"))
                  and (not ios or (manifest["workspace"] == "remote" and manifest.get("provider") == "m1"))
                  and all(manifest.get(key) == value for key, value in job.get("requires", {}).items())
                  and required.issubset(manifest.get("enforces", ()))]
    if not candidates:
        return None, "no compatible runner"
    if ios:
        return candidates[0][0], reason
    if rows is None:
        try:
            rows = signals() if any(manifest.get("provider") for _, manifest in candidates) else ()
        except (OSError, ValueError, RecursionError):
            rows = ()
    capacity_rows = (row for row in rows if isinstance(row, dict)
                     and (row.get("kind") == "reset" or row.get("event") in ("provider_exhausted", "route_observed")))
    capacity, resets, _ = evidence("placement", capacity_rows, time.time() if now is None else now)

    def score(candidate):
        _, manifest = candidate
        provider = manifest.get("provider")
        pressure = provider_load(provider, active_counts) / capacity[provider] if provider in capacity else 0
        return provider in resets, pressure >= 1, manifest["workspace"] != preferred, pressure

    chosen, manifest = min(candidates, key=score)
    if manifest["workspace"] != preferred and any(m["workspace"] == preferred for _, m in candidates):
        reason = "learned provider pressure"
    return chosen, reason


def choose(task_type, candidates, rows, *, blocked=(), active_counts=None, now=None, why=None):
    capacity, resets, stats = evidence(task_type, rows, time.time() if now is None else now, runner=live_runner(None))
    blocked = set(blocked) | resets

    def score(entry, explanation=None):
        selection = models.selection_for(entry, task_type)
        provider, model = selection["instanceId"], selection["model"].rsplit("/", 1)[-1]
        count, passed, succeeded, cost, seconds, early_ends = stats.get(
            (provider, model), stats.get((None, model), (0, 0, 0, 0, 0, 0)),
        )
        pressure = provider_load(provider, active_counts) / capacity[provider] if provider in capacity else 0
        load = models.load_of(entry, active_counts)
        if explanation is not None:
            explanation.update(provider=provider, observations=count, verified=passed, completed=succeeded,
                               cost_usd=cost, seconds=seconds, capacity=capacity.get(provider),
                               provider_pressure=pressure, active_on_route=load, early_ends=early_ends)
        return (pressure >= 1, -(passed / cost if cost else 0), early_ends / count if count else 0,
                -(succeeded / count if count else 0),
                seconds / count if seconds else float("inf"), pressure, load)

    available = (entry for entry in candidates
                 if not models.entry_blocked(entry, blocked)
                 and models.identity(models.selection_for(entry, task_type)) not in blocked
                 and entry["vendor"] not in resets and entry["selection"]["instanceId"] not in resets)
    selected = min(available, key=score, default=None)
    if selected is not None and why is not None:
        score(selected, why)
    return selected


def shadow_default(task_type, chosen, rows, *, ticket=None, request_id=None, candidates=None,
                   blocked=None, active_counts=None, now=None):
    if chosen != "default":
        return chosen
    try:
        config = os.environ.get("COORDQ_TICKETS_CONFIG") or Path.home() / ".coordinator/tickets.json"
        try:
            settings = models.read_json(config)
        except FileNotFoundError:
            settings = {}
        if not isinstance(settings, dict) or settings.get("routerShadow", "on") not in ("on", "off"):
            raise ValueError("routerShadow must be on or off")
        if settings.get("routerShadow") == "off":
            return chosen
        if ticket is None and request_id:
            request = journal.parse_request_id(request_id)
            if request["ticket"] is not None:
                ticket = f"{request['repo']}#{request['ticket']}"
        now = time.time() if now is None else now
        if candidates is None:
            candidates = models.in_order("fix" if task_type == "fix" else "build", task_type=task_type)
        alternatives = (entry for entry in candidates if models.selection_for(entry, task_type)["model"] != chosen)
        if blocked is None:
            blocked_path = models.blocked_path()
            provider_blocks = models.read_blocked_file(blocked_path)["blocked"]
            anchor = models._file_anchor(blocked_path, now)
            blocked = {key for key, data in provider_blocks.items() if models.expiry(data, anchor) > now}
        why = {}
        alternative = choose(task_type, alternatives, signals() if rows is None else rows,
                             blocked=blocked, active_counts=active_counts,
                             now=now, why=why)
        would_pick = models.selection_for(alternative, task_type)["model"] if alternative else None
        line = (json.dumps({"ts": now, "ticket": ticket, "task_type": task_type, "chosen": chosen,
                            "would_pick": would_pick, "why": why or {"outcome": "no eligible non-default model"}},
                           allow_nan=False) + "\n").encode("utf-8")
        journal_dir = Path(os.environ.get("COORD_JOURNAL_DIR") or journal.DEFAULT_DIR).expanduser()
        path = journal_dir.with_name("router-shadow.jsonl")
        path.parent.mkdir(parents=True, exist_ok=True)
        flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NONBLOCK | os.O_NOFOLLOW
        fd = os.open(path, flags, 0o600)
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise OSError("shadow target must be a regular file")
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            size = os.fstat(fd).st_size
            if os.write(fd, line) != len(line):
                os.ftruncate(fd, size)
                raise OSError("incomplete shadow write")
        finally:
            os.close(fd)
    except (OSError, ValueError, TypeError, ArithmeticError, RecursionError) as exc:
        try:
            print(f"router-shadow: could not record launch ({type(exc).__name__})", file=sys.stderr)
        except (OSError, ValueError):
            pass
    return chosen


def reviewer(builder_vendor, rows, *, candidates=None, blocked=(), now=None):
    excluded = {builder_vendor} if isinstance(builder_vendor, str) else set(builder_vendor or ())
    candidates = models.entries("review") if candidates is None else candidates
    selected = choose("review", (e for e in candidates if e["vendor"] not in excluded), rows,
                      blocked=blocked, now=now)
    return selected["selection"] if selected else None


def gate_model(builder_models, *, table, candidates, rows, blocked, exclude_vendors, now):
    builder_vendors = set()
    named_vendors = {}
    for group in models.LISTS:
        for entry in (table or {}).get(group, ()):
            name = entry["selection"]["model"].rsplit("/", 1)[-1]
            named_vendors.setdefault(name, entry["vendor"])
    for selection in builder_models:
        model = selection.get("model") if isinstance(selection, dict) else selection
        name = str(model or "").rsplit("/", 1)[-1].split(":")[0]
        vendor = named_vendors.get(name) or next(
            (vendor for prefix, vendor in models.VENDOR_PREFIXES if name.lower().startswith(prefix)), None
        )
        if vendor:
            builder_vendors.add(vendor)
    return (reviewer(builder_vendors | set(exclude_vendors), rows, candidates=candidates, blocked=blocked, now=now)
            or (exclude_vendors and reviewer(builder_vendors, rows, candidates=candidates, blocked=blocked, now=now))
            or None)


def rebalance_launch_args(args, *, entry, blocked, refused, unsupported, after_refusal):
    selection = args.get("modelSelection")
    if selection:
        ident = models.identity(selection)
        selection_blocked = (
            ident in blocked or (entry is not None and models.entry_blocked(entry, blocked))
            or ident in refused or (entry is not None and refused and models.entry_blocked(entry, refused))
        )
        if not (after_refusal and (selection_blocked or unsupported)):
            if selection_blocked:
                return "blocked"
            if unsupported:
                return "unsupported"
            return "keep"
    return "replace" if after_refusal else "reuse"


def available(list_name, task_type, *, active_counts=None, allow=None, blocked=None):
    blocked = models.blocked_identities() if blocked is None else blocked
    candidates = (e for e in models.in_order(list_name, task_type=task_type) if allow is None or allow(e))
    return choose(task_type, candidates, signals(), blocked=blocked, active_counts=active_counts)


def on_refusal(selection, task_type, list_name, *, active_counts, allow):
    refused = models.selection_identities(selection, list_name)
    return available(list_name, task_type, active_counts=active_counts, allow=allow,
                     blocked=models.blocked_identities(table=None) | refused)
