from collections import defaultdict
from hashlib import sha256
from itertools import combinations
import json
import re
import time

VERSION = 1
DAY = 86400
SLOW = 600


def _dated(rows):
    return sorted(
        (row for row in rows if isinstance(row, dict) and isinstance(row.get("ts"), (int, float))
         and -float("inf") < row["ts"] < float("inf") and isinstance(row.get("row_id"), str)),
        key=lambda row: (row["ts"], row["row_id"]),
    )


def _signals(row, queued):
    event, data = row.get("event"), row.get("data")
    if not isinstance(data, dict):
        return
    if event == "gate_finding":
        fingerprint = data.get("fingerprint")
        if isinstance(fingerprint, str) and fingerprint:
            yield "repeat_findings", sha256(fingerprint.encode()).hexdigest(), "Fix the recurring finding", ()
        reason = data.get("reason")
        if reason in ("logic", "size", "scope", "check", "proof", "conflict"):
            yield "bug_classes", reason, f"Fix {reason} failures", ()
    elif event == "attempt_ended":
        if data.get("status") in ("failed", "cut", "superseded"):
            yield "wasted_builds", data["status"], "Prevent wasted builds", ()
        started = data.get("started")
        if isinstance(started, (int, float)) and row["ts"] - started >= SLOW:
            yield "slow_steps", "build", "Shorten slow builds", ()
    elif event == "start_deferred" and isinstance(data.get("overlaps"), list):
        for overlap in data["overlaps"]:
            if not isinstance(overlap, dict) or type(overlap.get("ref")) is not int:
                continue
            blocker = str(overlap["ref"])
            yield "slow_steps", f"blocked:{blocker}", f"Land #{blocker} first", ()
            if (path := overlap.get("path")) == "coordinator/bin/runner.py":
                yield "slow_steps", "runner", "Split runner.py", ()
            elif isinstance(path, str) and path.startswith("coupled cell "):
                yield "slow_steps", "function_locks", "Review function locks for coupled-cell deferrals", ()
    elif event == "stack_base_unreadable":
        yield "slow_steps", "stacking", "Restore stacking on readable bases", ()
    elif event == "merged" and isinstance(data.get("files"), list):
        files = sorted({path for path in data["files"] if isinstance(path, str) and path})
        for left, right in combinations(files, 2):
            key = sha256(repr((left, right)).encode()).hexdigest()
            yield "co_change_coupling", key, f"Review the co-change of {left} and {right}", ()
    elif event in ("gate_queued", "launched") and row.get("kind") == "gate" and row.get("head") and row.get("pr"):
        key = (row.get("repo"), row["pr"], row["head"])
        if event == "gate_queued":
            queued[key] = row
        elif (start := queued.pop(key, None)) and row["ts"] - start["ts"] >= 300:
            yield "slow_steps", "review_slots", "Reduce the wait for review slots", (start["row_id"],)


def _groups(rows):
    groups, queued = defaultdict(dict), {}
    for row in rows:
        for query, key, lever, evidence in _signals(row, queued):
            metric = (row.get("repo"), query, key)
            groups[metric][row["row_id"]] = (row, lever, evidence)
    return groups


def deep(rows, days=7, *, end=None):
    """Return versioned findings for dated journal rows with stable row IDs."""
    rows = _dated(rows)
    if not rows:
        return []
    end = rows[-1]["ts"] if end is None else end
    groups = _groups(row for row in rows if end - days * DAY < row["ts"] <= end)
    findings = []
    for metric, by_id in sorted(groups.items(), key=lambda item: (-len(item[1]), str(item[0]))):
        repo, query, _ = metric
        if query in ("repeat_findings", "co_change_coupling") and len(by_id) < 2:
            continue
        evidence, tickets, baseline = set(), set(), 0
        lever = next(iter(by_id.values()))[1]
        for row, _, sources in by_id.values():
            evidence.update((row["row_id"], *sources))
            if repo and row.get("ticket"):
                tickets.add(f"{repo}#{row['ticket']}")
            baseline += row["ts"] > end - DAY
        predicted = {"metric": list(metric), "change": -1 if baseline else 0, "baseline": baseline, "end": end}
        findings.append({"version": VERSION, "query": query, "evidence": sorted(evidence), "lever": lever,
                         "frees": sorted(tickets), "predicted": predicted, "checked": None})
    return findings


def score(previous, rows):
    """Score count predictions against the next 24 hours of journal history."""
    rows = _dated(rows)
    scored, observed = [], {}
    for finding in previous:
        predicted = finding["predicted"]
        end = predicted["end"]
        checked = None
        if rows and rows[-1]["ts"] >= end + DAY:
            if end not in observed:
                observed[end] = _groups(row for row in rows if row["ts"] <= end + DAY)
            matches = observed[end].get(tuple(predicted["metric"]), {})
            count = sum(row["ts"] > end for row, _, _ in matches.values())
            change = count - predicted["baseline"]
            checked = {"count": count, "change": change, "met": change <= predicted["change"]}
        scored.append({**finding, "checked": checked})
    return scored


TICK = 30 * 60
WAIT_AGE = 2 * TICK
TICKET = re.compile(r"[\w.-]+/[\w.-]+#[1-9]\d*|#[1-9]\d*", re.ASCII)
CLAIM = re.compile(
    r"overlaps #[1-9]\d* on (.+)|(.+?) held by .+|hot file (.+?) is changed by open PR #[1-9]\d*"
)
WAIT_QUERIES = {
    "review_queue": ("open pull request", "a gate for this head", "review queue"),
    "dependency": ("text blockers:", "blocked by open", "on hold ("),
    "load": ("maxBuilders=", "builder admission is busy", "every builder is blocked", "load guard"),
}


def wait_reason(text):
    body = re.sub(r"^(?:(?:refused|claims): )+", "", text.strip())
    blockers = list(dict.fromkeys(TICKET.findall(body)))
    if match := CLAIM.fullmatch(body):
        claim = next(part for part in match.groups() if part)
        if claim.startswith("coupled cell "):
            return {"reason": "coupled_cell", "cell": claim.removeprefix("coupled cell "), "blockers": blockers}
        path, _, functions = claim.partition("::")
        return {"reason": "function_claim" if functions else "file_claim", "file": path,
                "functions": [name.strip() for name in functions.split(",") if name.strip()], "blockers": blockers}
    reason = next((kind for kind, phrases in WAIT_QUERIES.items() if any(p in body for p in phrases)), "unknown")
    return {"reason": reason, "blockers": blockers}


def _finding(query, row, frees, predicted):
    evidence = row.get("row_id") or "sha256:" + sha256(json.dumps(row, sort_keys=True).encode()).hexdigest()
    return {"version": VERSION, "query": query, "evidence": [evidence], "lever": None,
            "frees": frees, "predicted": predicted, "checked": None}


def tick(rows, *, now=None):
    now = time.time() if now is None else now
    current = (r for r in rows if isinstance(r, dict) and type(r.get("ts")) in (int, float)
               and now - WAIT_AGE < r["ts"] <= now and isinstance(r.get("data"), dict))
    waiting, capacity = {}, None
    for row in sorted(current, key=lambda r: r["ts"]):
        event, data = row.get("event"), row["data"]
        repo, ticket = row.get("repo"), row.get("ticket")
        if event == "builder_capacity" and row["ts"] > now - TICK and all(type(data.get(k)) is int and data[k] >= 0 for k in ("max", "live")):
            capacity = row
        if not isinstance(repo, str) or not re.fullmatch(r"[1-9][0-9]*", str(ticket)):
            continue
        ref = f"{repo}#{ticket}"
        if event in ("ticket_started", "ticket_closed", "ticket_abandoned", "merged", "partial_merged") or (
            event == "launched" and row.get("kind") == "build"):
            waiting.pop(ref, None)
        elif event == "start_deferred":
            overlaps = data.get("overlaps")
            reasons = [wait_reason(f"overlaps #{o['ref']} on {o['path']}") for o in overlaps
                       if isinstance(o, dict) and type(o.get("ref")) is int and isinstance(o.get("path"), str)
                       ] if isinstance(overlaps, list) else []
            waiting[ref] = (row, reasons or [wait_reason("")])
        elif event == "refused":
            reason = wait_reason(str(data.get("reason") or ""))
            previous = waiting.get(ref)
            if not previous or reason not in previous[1]:
                waiting[ref] = (row, [reason])
    result = [_finding("wait", row, [ref], {"metric": "waiting_tickets", "change": -1, "reasons": reasons})
              for ref, (row, reasons) in sorted(waiting.items())]
    if capacity:
        maximum, live = capacity["data"]["max"], capacity["data"]["live"]
        result.append(_finding("idle_capacity", capacity, [],
                               {"metric": "idle_builders", "change": 0, "max": maximum,
                                "live": live, "idle": maximum - live}))
    return result


def replay(rows, start, end):
    rows = tuple(rows)
    first = int(-(-start // TICK)) * TICK
    return [(boundary, tick(rows, now=boundary))
            for boundary in range(first, int(end // TICK) * TICK + 1, TICK)]
