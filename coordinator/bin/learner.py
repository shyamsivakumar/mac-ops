from collections import Counter, defaultdict
from hashlib import sha256
from itertools import combinations
import re

VERSION = 1
DAY = 86400
SLOW = 600
TICK = 1800
BLOCKER = re.compile(r"[\w.-]+/[\w.-]+#\d+|#\d+")
PATHS = (re.compile(r"overlaps #\d+ on (.+)"), re.compile(r"(.+?) held by "),
         re.compile(r"hot file (\S+) is changed by open PR"))
KINDS = (("review_queue", re.compile(r"open pull request #\d+ already references|a gate for this head is already recorded")),
         ("dependency", re.compile(r"text blockers:|blocked by open")),
         ("load", re.compile(r"maxBuilders=|builder admission is busy|every builder is blocked")))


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


def wait_reason(text):
    """Classify a refusal or deferral text into a reason with its file, functions and blocker."""
    body = re.sub(r"^(claims|refused): ", "", text)
    file, functions = None, []
    for pattern in PATHS:
        if match := pattern.match(body):
            file = match[1]
            if file.startswith("coupled cell "):
                reason = "coupled_cell"
            elif "::" in file:
                reason = "function_claim"
                file, names = file.split("::", 1)
                functions = names.split(",")
            else:
                reason = "file_claim"
            break
    else:
        reason = next((kind for kind, pattern in KINDS if pattern.search(body)), "unknown")
    blocker = BLOCKER.search(body)
    return {"reason": reason, "file": file, "functions": functions,
            "blocker": blocker[0] if blocker else None, "text": text}


def _wait_text(row):
    data = row["data"]
    if row["event"] == "refused":
        return data["reason"]
    overlap = next((o for o in data["overlaps"] if isinstance(o, dict)), {})
    return f"overlaps #{overlap.get('ref')} on {overlap.get('path')}"


def tick(rows, *, now):
    """Return the wait reason of each waiting ticket and the idle builder capacity in one tick window."""
    latest, capacity = {}, None
    for row in _dated(rows):
        if not now - TICK < row["ts"] <= now:
            continue
        data = row.get("data") if isinstance(row.get("data"), dict) else {}
        event = row.get("event")
        if event == "builder_capacity" and type(data.get("max")) is int and type(data.get("live")) is int:
            capacity = row
        elif (event == "ticket_started"
              or (event == "refused" and isinstance(data.get("reason"), str)
                  and (row.get("ticket") or row.get("actor") == "coordq"))
              or (event == "start_deferred" and isinstance(data.get("overlaps"), list))):
            latest[f"{row.get('repo')}#{row.get('ticket') or row.get('pr')}"] = row
    findings, loaded = [], []
    for ref, row in latest.items():
        if row["event"] == "ticket_started":
            continue
        found = wait_reason(_wait_text(row))
        text = found.pop("text")
        detail = " ".join(filter(None, [found["file"], ",".join(found["functions"]), found["blocker"]]))
        loaded += [ref] * (found["reason"] == "load")
        findings.append({"version": VERSION, "query": "wait", "evidence": [row["row_id"]],
                         "lever": f"Clear {found['reason']} wait: {detail or text}", "frees": [ref],
                         "predicted": {"metric": "waiting_tickets", "change": -1, "at": now, **found},
                         "checked": None})
    if capacity:
        limit, live = capacity["data"]["max"], capacity["data"]["live"]
        idle = max(0, limit - live)
        findings.append({"version": VERSION, "query": "idle_capacity", "evidence": [capacity["row_id"]],
                         "lever": f"Start {idle} more builders", "frees": sorted(loaded),
                         "predicted": {"metric": "idle_builders", "change": -idle, "at": now,
                                       "max": limit, "live": live, "idle": idle}, "checked": None})
    return sorted(findings, key=lambda finding: (finding["query"], finding["frees"]))


def summary(findings):
    """Reduce tick findings to the fields journaled per tick."""
    waiting = {f["frees"][0]: f["predicted"]["reason"] for f in findings if f["query"] == "wait"}
    capacity = next((f["predicted"] for f in findings if f["query"] == "idle_capacity"), {})
    return {"idle": capacity.get("idle"), "max": capacity.get("max"), "live": capacity.get("live"),
            "waiting": waiting, "reasons": dict(Counter(waiting.values()))}


def replay(rows, start, end):
    """Run tick at each 30-minute boundary after start up to and including end."""
    rows = list(rows)
    first = int(start // TICK + 1) * TICK
    return [(boundary, tick(rows, now=boundary)) for boundary in range(first, int(end // TICK) * TICK + 1, TICK)]
