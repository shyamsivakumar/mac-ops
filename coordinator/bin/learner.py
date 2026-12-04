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
    if isinstance(previous, dict):
        predicted = previous["predicted"]
        checked = None
        if rows and rows[-1][0] - predicted["boundary"] == TICK:
            observed = idle_while_blocked(rows[-1][1])
            if observed is not None:
                change = observed - predicted["idle"]
                checked = {"count": observed, "change": change, "met": change <= predicted["change"]}
        return {**previous, "checked": checked}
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
DEPARTURES = ("ticket_closed", "ticket_abandoned")
TICKET = re.compile(r"[\w.-]+/[\w.-]+#[1-9]\d*|#[1-9]\d*", re.ASCII)
CLAIM = re.compile(
    r"overlaps #[1-9]\d* on (.+)|(.+?) held by .+|hot file (.+?) is changed by open PR #[1-9]\d*"
)
OPEN_BLOCKERS = "blocked by open "
TEXT_BLOCKERS = "text blockers:"
TEXT_REFERENCE = re.compile(
    rf"(?:[A-Z][A-Z0-9]*-[0-9]+ \(({TICKET.pattern})\)|({TICKET.pattern}))"
    r"( is (?:still )?open| could not be read| is not merged)?",
    re.ASCII,
)
WAIT_QUERIES = {
    "review_queue": ("open pull request", "a gate for this head", "review queue"),
    "stacking": ("stack base unreadable", "stacking refused"),
    "load": ("maxBuilders=", "builder admission is busy", "every builder is blocked", "load guard"),
}


def _text_waits(text):
    for clause in text.split(";"):
        clause = clause.strip()
        if clause.startswith("the body requires an approval before building:"):
            yield {"reason": "approval", "blockers": []}
            return
        match = TEXT_REFERENCE.fullmatch(clause)
        if match:
            keyed, bare, state = match.groups()
            kind = "dependency" if state in (None, " is open", " is still open") else "unknown"
            yield {"reason": kind, "blockers": [keyed or bare]}
        else:
            yield {"reason": "unknown", "blockers": []}


def _wait_reasons(text):
    body = re.sub(r"^(?:(?:refused|claims): )+", "", text.strip())
    if body.startswith(TEXT_BLOCKERS):
        return list(_text_waits(body.removeprefix(TEXT_BLOCKERS)))
    primary, separator, extra = body.partition(f"; {TEXT_BLOCKERS}")
    if primary.startswith(OPEN_BLOCKERS):
        refs = [ref.strip() for ref in primary.removeprefix(OPEN_BLOCKERS).split(",")]
        valid = [ref for ref in refs if TICKET.fullmatch(ref)]
        kind = "dependency" if len(valid) == len(refs) else "unknown"
        return [{"reason": kind, "blockers": list(dict.fromkeys(valid))}, *(_text_waits(extra) if separator else ())]
    if primary == "issue is closed":
        return [{"reason": "closed_issue", "blockers": []}, *(_text_waits(extra) if separator else ())]
    blockers = list(dict.fromkeys(TICKET.findall(body)))
    if body.startswith("on hold ("):
        return [{"reason": "dependency", "blockers": blockers, "hold": True}]
    if match := CLAIM.fullmatch(body):
        claim = next(part for part in match.groups() if part)
        if claim.startswith("coupled cell "):
            return [{"reason": "coupled_cell", "cell": claim.removeprefix("coupled cell "), "blockers": blockers}]
        path, _, functions = claim.partition("::")
        return [{"reason": "function_claim" if functions else "file_claim", "file": path,
                 "functions": [name.strip() for name in functions.split(",") if name.strip()], "blockers": blockers}]
    reason = next((kind for kind, phrases in WAIT_QUERIES.items() if any(p in body for p in phrases)), "unknown")
    return [{"reason": reason, "blockers": blockers}]


def wait_reason(text):
    return _wait_reasons(text)[0]


def _closed_wait(reasons):
    return (isinstance(reasons, list) and bool(reasons) and isinstance(reasons[0], dict)
            and reasons[0].get("reason") == "closed_issue")


def _evidence(row):
    row_id = row.get("row_id")
    return row_id if isinstance(row_id, str) and row_id else "sha256:" + sha256(json.dumps(row, sort_keys=True).encode()).hexdigest()


def _finding(query, row, frees, predicted):
    return {"version": VERSION, "query": query, "evidence": [_evidence(row)], "lever": None,
            "frees": frees, "predicted": predicted, "checked": None}


def _snapshot(rows, now, closed_tickets):
    current = (r for r in rows if isinstance(r, dict) and type(r.get("ts")) in (int, float)
               and now - WAIT_AGE < r["ts"] <= now and isinstance(r.get("data"), dict))
    waiting, activity, capacity = {}, [], None
    lifecycle = {"enqueued": "ready", "launched": "start", "dropped": "queue_exit"}
    for row in sorted(current, key=lambda r: r["ts"]):
        event, data = row.get("event"), row["data"]
        repo, ticket = row.get("repo"), row.get("ticket")
        if event == "builder_capacity" and row["ts"] > now - TICK and all(type(data.get(k)) is int and data[k] >= 0 for k in ("max", "live")):
            capacity = row
        if not isinstance(repo, str) or not re.fullmatch(r"[1-9][0-9]*", str(ticket)):
            continue
        ref = f"{repo}#{ticket}"
        reasons = _wait_reasons(str(data.get("reason") or "")) if event == "refused" else []
        if _closed_wait(reasons):
            event = "ticket_closed"
        query = "queue_exit" if event in DEPARTURES else None
        if isinstance(event, str) and row.get("kind") == "build":
            query = lifecycle.get(event, query)
        if query and row["ts"] > now - TICK:
            activity.append(_finding(query, row, [ref], {"metric": "ready_tickets", "change": 0}))
        if event in (*DEPARTURES, "ticket_started", "merged", "partial_merged") or (
            event == "launched" and row.get("kind") == "build"):
            waiting.pop(ref, None)
        elif event == "start_deferred":
            overlaps = data.get("overlaps")
            reasons = [
                wait_reason(f"overlaps #{o['ref']} on {o['path']}")
                if isinstance(o, dict) and type(o.get("ref")) is int and o["ref"] > 0
                and isinstance(o.get("path"), str) and o["path"].strip()
                else wait_reason("")
                for o in overlaps
            ] if isinstance(overlaps, list) else []
            waiting[ref] = (row, reasons or [wait_reason("")])
        elif event == "stack_base_unreadable":
            waiting[ref] = (row, [{"reason": "stacking", "blockers": []}])
        elif event == "refused":
            previous = waiting.get(ref)
            if previous and previous[0]["event"] == "start_deferred" and len(reasons) == 1 and reasons[0] in previous[1]:
                continue
            if not previous or reasons != previous[1]:
                waiting[ref] = (row, reasons)
    result = []
    for ref, (row, reasons) in sorted(waiting.items()):
        predicted = {"metric": "waiting_tickets", "change": -1, "reasons": reasons}
        repo = ref.partition("#")[0].lower()
        blocked_by = {repo + name if name.startswith("#") else name.lower()
                      for reason in reasons if reason["reason"] == "dependency" and not reason.get("hold")
                      for name in reason["blockers"]}
        if closed := blocked_by & closed_tickets.keys():
            predicted["closed_dependencies"] = {ref: closed_tickets[ref] for ref in sorted(closed)}
        result.append(_finding("wait", row, [ref], predicted))
    if capacity:
        maximum, live = capacity["data"]["max"], capacity["data"]["live"]
        result.append(_finding("idle_capacity", capacity, [],
                               {"metric": "idle_builders", "change": 0, "max": maximum,
                                "live": live, "idle": maximum - live}))
    return result + activity


def replay(rows, start, end):
    rows = tuple(rows)
    first = int(-(-start // TICK)) * TICK
    ticks = []
    for boundary in range(first, int(end // TICK) * TICK + 1, TICK):
        _, _, _, closed = _source_activity(rows, boundary)
        ticks.append((boundary, _snapshot(rows, boundary, closed)))
        ticks[-1] = (boundary, _assess(ticks[-49:]))
    return ticks

LEVER_NAMES = {
    "review_queue": "Fast-track review",
    "coupled_cell": "Review function-level locking for",
    "dependency": "Fast-track blocking ticket",
    "file_claim": "Split the whole-file claim on",
    "function_claim": "Review function claims on",
    "load": "Review overflow capacity for",
    "stacking": "Review stacking on",
    "hold": "Review Shyam's hold on",
    "review_slots": "Review available review slots for",
}


def idle_while_blocked(findings):
    capacity = next((f["predicted"]["idle"] for f in findings if f["query"] == "idle_capacity"), None)
    if capacity is None:
        return None
    return max(0, capacity) if any(f["query"] == "wait" for f in findings) else 0


def levers(ticks):
    if len(ticks) < 2:
        return None
    (prior, before), (boundary, current) = ticks[-2:]
    idle = idle_while_blocked(current)
    if boundary - prior != TICK or idle is None or idle <= 0 or not idle_while_blocked(before):
        return None
    groups = defaultdict(list)
    holds = {f["frees"][0].lower() for f in current if f["query"] == "wait"
             and any(r.get("hold") for r in f["predicted"]["reasons"])}
    for finding in current:
        if finding["query"] != "wait" or finding["predicted"].get("closed_dependencies"):
            continue
        ref = finding["frees"][0]
        repo = ref.partition("#")[0].lower()
        targets = {}
        for reason in finding["predicted"]["reasons"]:
            kind = reason["reason"]
            blockers = {(repo + name if name.startswith("#") else name.lower()): name for name in reason["blockers"]}
            if reason.get("hold"):
                blockers = {ref.lower(): ref}
            if kind not in LEVER_NAMES or len(blockers) > 1:
                break
            blocker, label = next(iter(blockers.items()), ("", ""))
            if reason.get("hold"):
                kind = "hold"
            elif kind == "dependency":
                if not blocker or blocker in holds:
                    break
                label = blocker
            elif kind == "review_queue" and not blocker:
                kind = "review_slots"
            scope = reason.get("cell") or reason.get("file") or ""
            if functions := reason.get("functions"):
                scope += "::" + ",".join(sorted(set(functions)))
            fallback = ref if not (scope or blocker) else ""
            target_repo = "" if kind == "dependency" else repo
            targets[kind, target_repo, scope, blocker, fallback] = " ".join(filter(None, (scope, label))) or fallback
        else:
            if len(targets) == 1:
                key, label = next(iter(targets.items()))
                groups[key].append((finding, label))
    if not groups:
        return None
    (kind, *_), matches = min(groups.items(), key=lambda item: (-len(item[1]), item[0]))
    waits = [finding for finding, _ in matches]
    subject = min(label for _, label in matches)
    frees = sorted({ref for row in waits for ref in row["frees"]})
    samples = [next(f for f in before if f["query"] == "wait"),
               *(f for f in before + current if f["query"] == "idle_capacity")]
    return {"version": VERSION, "query": "top_lever", "evidence": sorted({rid for row in waits + samples for rid in row["evidence"]}),
            "lever": f"{LEVER_NAMES[kind]} {subject}", "frees": frees,
            "predicted": {"metric": "idle_while_blocked", "change": -min(idle, len(frees)),
                          "idle": idle, "boundary": boundary, "kind": kind, "subject": subject}, "checked": None}


def liveness(ticks):
    pending, late, current, boundary = {}, [], [], 0
    for boundary, current in ticks:
        for finding in current:
            if finding["query"] == "ready":
                ref = finding["frees"][0]
                pending.setdefault(ref.lower(), (ref, boundary))
            elif finding["query"] in ("start", "queue_exit"):
                pending.pop(finding["frees"][0].lower(), None)
    waits = {f["frees"][0].lower(): f["predicted"]["reasons"] for f in current if f["query"] == "wait"}
    for key, (ref, since) in sorted(pending.items()):
        if boundary - since >= 2 * TICK:
            late.append({"ticket": ref, "reasons": waits.get(key, [])})
    return {"late": late, "violations": sum(not any(reason["reason"] != "unknown" for reason in entry["reasons"])
                                             for entry in late)}


def _assess(ticks):
    _, current = ticks[-1]
    ranked = levers(ticks)
    results = current + ([ranked] if ranked else [])
    previous = next((f for f in ticks[-2][1] if f["query"] == "top_lever" and f["checked"] is None
                     and f["predicted"]["boundary"] == ticks[-2][0]), None) if len(ticks) > 1 else None
    if previous is not None and (observed := score(previous, ticks))["checked"] is not None:
        results.append(observed)
    overdue = liveness(ticks)
    if overdue["late"]:
        results.append({"version": VERSION, "query": "liveness", "evidence": [], "lever": None,
                        "frees": [item["ticket"] for item in overdue["late"]],
                        "predicted": {"metric": "liveness_violations", "change": 0, **overdue}, "checked": None})
    return results


def _receipt_closures(data, ts):
    findings = data.get("findings")
    for finding in findings if isinstance(findings, list) else ():
        if not isinstance(finding, dict) or finding.get("query") != "wait" or finding.get("version") != VERSION:
            continue
        predicted = finding.get("predicted")
        closed = predicted.get("closed_dependencies") if isinstance(predicted, dict) else None
        for ref, stamp in closed.items() if isinstance(closed, dict) else ():
            if (isinstance(ref, str) and not ref.startswith("#") and TICKET.fullmatch(ref)
                and type(stamp) in (int, float) and -float("inf") < stamp <= ts):
                yield ref.lower(), stamp


def _source_activity(rows, now):
    closed_evidence, ready_at, departed_at, started_at, carried = set(), {}, {}, {}, {}
    for index, row in enumerate(rows):
        if not isinstance(row, dict) or type(ts := row.get("ts")) not in (int, float) or not ts <= now:
            continue
        event, data = row.get("event"), row.get("data")
        if not isinstance(data, dict):
            continue
        if event == "learner_tick":
            for ref, stamp in _receipt_closures(data, ts):
                carried[ref] = max(stamp, carried.get(ref, stamp))
        if event not in ("enqueued", "refused", "ticket_started", *DEPARTURES):
            continue
        repo, ticket = row.get("repo"), row.get("ticket")
        if not isinstance(repo, str) or not re.fullmatch(r"[1-9][0-9]*", str(ticket)):
            continue
        stamp = (ts, index)
        ref = f"{repo.lower()}#{ticket}"
        if event == "ticket_started":
            started_at[ref] = max(stamp, started_at.get(ref, stamp))
        if event == "enqueued" and row.get("kind") == "build":
            ready_at[_evidence(row)] = stamp
        text = str(data.get("reason") or "")
        refused_closed = event == "refused" and "issue is closed" in text and _closed_wait(_wait_reasons(text))
        if refused_closed:
            closed_evidence.add(_evidence(row))
        if refused_closed or event in DEPARTURES:
            departed_at[ref] = max(stamp, departed_at.get(ref, stamp))
    known_closed = departed_at.copy()
    for ref, stamp in carried.items():
        if ref not in known_closed or stamp > known_closed[ref][0]:
            known_closed[ref] = (stamp, float("inf"))
    closed = {ref: stamp[0] for ref, stamp in known_closed.items() if started_at.get(ref, stamp) <= stamp}
    return closed_evidence, ready_at, departed_at, closed


def tick(rows, *, now=None):
    now = time.time() if now is None else now
    boundary = int(now // TICK) * TICK
    rows = tuple(rows)
    history = {}
    closed_evidence, ready_at, departed_at, closed_tickets = _source_activity(rows, now)
    for row in rows:
        if not isinstance(row, dict) or row.get("event") != "learner_tick" or not isinstance(data := row.get("data"), dict):
            continue
        at, findings = data.get("boundary"), data.get("findings")
        if type(at) is int and at < boundary and isinstance(findings, list) and all(
            isinstance(f, dict) and {"version", "query", "frees", "evidence", "predicted", "checked"} <= f.keys()
            and f["version"] == VERSION and isinstance(f["predicted"], dict) for f in findings
        ):
            history[at] = []
            recorded_at = row.get("ts", at)
            fallback = (recorded_at if type(recorded_at) in (int, float) and at <= recorded_at <= now else at, float("inf"))
            for finding in findings:
                evidence = finding["evidence"]
                source = next((rid for rid in evidence if isinstance(rid, str)), None) if isinstance(evidence, list) else None
                if finding["query"] == "wait" and (
                    source in closed_evidence or _closed_wait(finding["predicted"].get("reasons"))
                ):
                    continue
                tickets = finding["frees"]
                if finding["query"] == "ready" and isinstance(tickets, list) and tickets and isinstance(tickets[0], str):
                    if (closed := departed_at.get(tickets[0].lower())) and ready_at.get(source, fallback) <= closed:
                        continue
                history[at].append(finding)
    return _assess([*sorted(history.items()), (boundary, _snapshot(rows, now, closed_tickets))])
