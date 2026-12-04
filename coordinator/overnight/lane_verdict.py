"""lane_verdict: moved from lane_driver.py (split part 2, pure move). Runs in lane_driver's namespace."""
from contextlib import closing
import fcntl
import json as _json
import os as _os
import re as _re
import sqlite3 as _sqlite3
import time as _time
from pathlib import Path
from typing import TYPE_CHECKING
import gate_policy as _gate_policy
import journal as _journal

if TYPE_CHECKING:
    from lane_driver import (  # noqa: F401
        CFG, COORDQ, DRY, FINDING_CLASSES, OVER_CAP_FILES, OVER_CAP_LINES, QUEUE, _PASS_CFG,
        RECEIPTS, SIZE_BLOCKER, SNAPSHOT, api_json_pages, complete_pass, gate_policy,
        gate_receipt_names, gate_score, gate_vote, issue_record, journal, journal_once, json,
        last_reply, open_prs, os, publish_decision, re, read_json,
        read_thread, read_verdict, reply_updated_at, run, settle_dead_run, subprocess, thread_gone, thread_missing,
        time,
    )


def scope_refused(repo, number, head, queue=None):
    if not repo or not head:
        return False
    if queue is None:
        try:
            with open(QUEUE) as handle:
                queue = json.load(handle)
        except (OSError, ValueError):
            return False
    if not isinstance(queue, dict):
        return False
    heads = queue.get("scopeHeads")
    state = heads.get(f"gate:{repo}#{number}:{head}") if isinstance(heads, dict) else None
    refused = state.get("refused") if isinstance(state, dict) else None
    return isinstance(refused, list) and len(refused) > 0


def gatekeep_gave_up(repo, number, head):
    queue = json.load(open(QUEUE)) if os.path.exists(QUEUE) else {}
    state = (queue.get("gatedHeads") or {}).get(f"gate:{repo}#{number}:{head}")
    return isinstance(state, dict) and bool(state.get("givenUp"))


def gate_in_flight(thread_id, reader=None):
    from lane_merge import job_query
    status = ((reader or read_thread)(job_query(thread_id), {}).get("thread") or {}).get("status")
    return status in ("running", "queued", "starting", "preparing")


def classify_failure(report, size, prev_lines):
    if size == "recut":
        return "size"
    if "fails the same on origin/main" in report.lower():
        return "environment"
    findings = read_verdict(report)[1]
    if not findings:
        return "logic"
    blocking = [(f["path"], f.get("line")) for f in findings if f["severity"] in ("critical", "major")]
    if not blocking:
        return "minor_only"
    if all(line in prev_lines.get(path, ()) for path, line in blocking):
        return "moved_bar"
    return "logic"


def finding_class(report):
    findings = read_verdict(report)[1]
    texts = [f["text"] for f in findings if f["severity"] in ("critical", "major")]
    if not findings:
        texts = [part for part in report.split("\n\n") if re.search(r"(?i)\b(?:critical|major)\b", part)]
    if not texts:
        return None
    return next((name for name, pattern in FINDING_CLASSES if pattern.search(texts[0].split(". ")[0])), "logic")


def size_exempt(repo, pr):
    refs = re.findall(r"\bRefs #(\d+)", pr.get("body") or "")
    labels = [label["name"] for label in pr.get("labels") or []]
    labels += [label["name"] for ref in refs for label in (issue_record(SNAPSHOT, repo, ref) or {"labels": []})["labels"]]
    return "gate:whole" in labels or "type:large" in labels


def fail_size(repo, number, head, ledger, report):
    lead = next((part for part in report.split("\n\n") if part.strip()), "")
    pr = next((p for p in SNAPSHOT.get("repos", {}).get(repo, {}).get("prs", []) if p["number"] == number), {})
    if not SIZE_BLOCKER.search(lead) or size_exempt(repo, pr):
        return "ok"
    key = f"size:{repo}#{number}:{head}"
    if key not in ledger:
        try:
            raw_files = api_json_pages(f"repos/{repo}/pulls/{number}/files?per_page=100")
            files = [
                ({**f, "binary": True} if f.get("status") == "modified" and not f.get("patch")
                 and f.get("additions", 0) == 0 and f.get("deletions", 0) == 0 else f)
                for f in raw_files
            ]
            if gate_policy.is_deletion_only(files, OVER_CAP_LINES) or (
                    repo not in gate_policy.STRICT_SIZE_REPOS and gate_policy.is_new_web_only(files)):
                ledger[key] = "ok"
            else:
                lines, count = gate_policy.code_size(files)
                ledger[key] = "recut" if lines > OVER_CAP_LINES or count > OVER_CAP_FILES else "ok"
        except (subprocess.CalledProcessError, ValueError):
            return "ok"
    return ledger[key]


def route_for(cls):
    return "recut" if cls == "size" else "today"


def failure_class(report, size, prev_lines):
    cls = classify_failure(report, size, prev_lines)
    return (finding_class(report) or cls) if cls == "logic" else cls


def verdict_builder_models(thread_id):
    try:
        with open(RECEIPTS) as handle:
            receipts = json.load(handle)
    except (OSError, ValueError):
        return None, None
    if not isinstance(receipts, dict):
        return None, None
    raw_models = receipts.get(f"builder_models:{thread_id}")
    cleaned = [m.strip() for m in raw_models if isinstance(m, str) and m.strip()] if isinstance(raw_models, list) else []
    primary = receipts.get(f"builder_model:{thread_id}")
    primary = primary.strip() if isinstance(primary, str) and primary.strip() else (cleaned[0] if cleaned else None)
    return primary, cleaned or None


def verdict_reviewer(thread, report):
    fields = dict(reviewer_model=None, reviewer_effort=None, base_sha=None)
    if not report:
        return fields
    path = Path(_os.environ.get("T3_STATE_DB") or "~/.t3/userdata/statev2.sqlite").expanduser().absolute()
    try:
        with closing(_sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.2)) as db:
            deadline = _time.monotonic() + 0.2
            db.set_progress_handler(lambda: _time.monotonic() >= deadline, 1000)
            matches = db.execute("""
                SELECT DISTINCT r.run_id, json_extract(p.payload_json, '$.model'),
                       json_extract(r.payload_json, '$.modelSelection.options'),
                       (SELECT json_extract(initial.payload_json, '$.workspacePreparation.baseRef')
                        FROM orchestration_v2_projection_runs initial
                        WHERE initial.thread_id = r.thread_id AND initial.ordinal <= r.ordinal
                          AND json_extract(initial.payload_json, '$.workspacePreparation.type') = 'worktree'
                        ORDER BY initial.ordinal DESC LIMIT 1)
                FROM orchestration_v2_projection_turn_items i
                JOIN orchestration_v2_projection_runs r ON r.run_id = i.run_id AND r.thread_id = i.thread_id
                LEFT JOIN orchestration_v2_projection_provider_turns p
                     ON p.provider_turn_id = i.provider_turn_id AND p.thread_id = i.thread_id
                WHERE i.thread_id = ? AND i.type = 'assistant_message'
                  AND rtrim(json_extract(i.payload_json, '$.text'), char(9,10,11,12,13,32)) = ?
                LIMIT 2
            """, (thread, report.rstrip())).fetchall()
    except _sqlite3.Error:
        return fields
    if len(matches) != 1:
        return fields
    _, model, raw_options, base = matches[0]
    try:
        options = _json.loads(raw_options or "[]")
    except (TypeError, ValueError, RecursionError):
        options = []
    efforts = {option["value"] for option in (options if isinstance(options, list) else [])
               if isinstance(option, dict) and option.get("id") in ("reasoningEffort", "effort")
               and isinstance(option.get("value"), str)
               and _re.fullmatch(r"[a-zA-Z0-9_-]{1,24}", option["value"])}
    fields["reviewer_model"] = model if isinstance(model, str) and _re.fullmatch(r"[A-Za-z0-9_.:/@+-]{1,160}", model) else None
    fields["reviewer_effort"] = efforts.pop() if len(efforts) == 1 else None
    fields["base_sha"] = base if isinstance(base, str) and _re.fullmatch(r"[0-9a-f]{40}", base) else None
    return fields


FINDING = _re.compile(r"^\s*(?:[-*>] +|\d+[.)] +)?(?:#{1,6} +)?\**\[?(critical|major|minor)\b"
                     r"(?:\]|\*+|[ \t]*(?:\d+[.:)]|[:.,—–·-]|(?=\()))[ \t]*\**[ \t]*", _re.I | _re.M)
END = _re.compile(r"\n[ \t]*(?:#{1,6} |(?:CHECK|PROVIDES|VERDICT):|```json\b)", _re.I)
LOCATION = _re.compile(r"[\w./-]+:\d+(?::\d+)?(?:[,–-]\d+)*")
LINK = _re.compile(r"\[([^\]\n]+)\]\(([^)\n]+)\)")
FINDING_PATH = _re.compile(
    r"(?<![\w./:@-])(?:[.~]?/)?(?:"
    r"(?:[\w.-]+/){2,}[\w-]+|"
    r"(?:[\w.-]+/)*(?:[\w.-]*\.[A-Za-z][\w-]*|[\w-]+(?=:\d)|Makefile|Dockerfile|README|LICENSE))"
    r"(?![\w/-]|\.[\w-])"
)
REFUSALS = {
    "SIZE_CAP": r"\bover (?:the )?(?:size|line|file) cap\b|\b(?:exceeds?|against) (?:the )?(?:strict )?(?:\d+[- ](?:runtime |code )?(?:lines?|files?)|size) (?:cap|limit)\b",
    "ROUND_CAP": r"\breached the (?:gate )?round cap\b|\bround cap (?:reached|exhausted)\b",
    "PROOF_RECEIPT": r"\b(?:missing|invalid) (?:check )?proof receipt\b|\bproof receipt (?:is (?:missing|invalid|stale)|names the wrong head)\b",
    "POLICY_SCOPE": r"\bout-of-scope (?:edits?|runtime changes?)\b|\boutside (?:the |this )?(?:ticket(?:'s)? |declared |allowed )scope\b|\bscope check refused\b",
}
MODES = {*REFUSALS, "LOGIC_STATE", "LOGIC_WRONG_RESULT", "CLAIM_UNMET", "PROOF_GAP", "unlabeled"}
FINDING_EVENT, LABEL_EVENT = "gate_finding", "gate_finding_label"

def findings(source, report, *, at_verdict=False, test_checkout=None):
    block, outcome = _gate_policy.parse_verdict(report), _gate_policy.verdict(report)
    failed_report = (block or {}).get("verdict", outcome) == "FAIL" and outcome != "PASS"
    if not (failed_report or at_verdict):
        return
    structured = block is not None and failed_report
    if structured:
        records = [(entry["severity"], entry["path"].strip(), entry["text"]) for entry in block["findings"]]
    elif block is None and outcome != "PASS":
        parts = FINDING.split(report)
        records = [(parts[i], "", END.split(parts[i + 1], maxsplit=1)[0].strip()) for i in range(1, len(parts), 2)]
    else:
        records = []

    parsed = [(i, severity.lower(), path, text) for i, (severity, path, text) in enumerate(records, 1)
              if severity.lower() in {"critical", "major", "minor"} and text.strip()]
    if at_verdict and (not parsed or (structured and len(parsed) != len(records))):
        parsed = [(1, None, "", report)]

    for index, severity, path, text in parsed:
        lead = _re.split(r"\n[ \t]*\n", text, maxsplit=1)[0] if severity and not structured else text
        plain = LOCATION.sub(" ", LINK.sub(r"\1", lead))
        fingerprint = " ".join(_re.findall(r"\w+", plain.casefold()))
        mode = (next((name for name, pattern in REFUSALS.items() if _re.search(pattern, plain, _re.I)), "unlabeled")
                if severity else "unparsed")
        refs = LINK.sub(lambda match: match[1] if FINDING_PATH.search(match[1]) else match[2], text)
        paths = [path] if path and path.casefold() != "n/a" else []
        paths.extend(FINDING_PATH.findall(_re.sub(r"https?://\S+", "", refs)))
        row = {**{k: source.get(k) for k in ("repo", "pr", "head", "thread", "ticket")}, "finding_index": index,
               "severity": severity, "text": text, "fingerprint": fingerprint, "paths": list(dict.fromkeys(paths)),
               "builder_model": source["data"].get("builder_model"), "mode": mode,
               "reason": source["data"].get("class"), "observed_at": source["ts"]}
        if test_checkout is not None and severity == "major":
            from proof_run import finding_test_red
            attachment = block["findings"][index - 1].get("failing_test") if structured else None
            row["failing_test"] = attachment
            row["test_result"] = ({"state": "none", "output": attachment}
                                  if isinstance(attachment, str) and _re.fullmatch(r"none \(.+\)", attachment)
                                  else finding_test_red(test_checkout, source["head"], attachment))
        yield row

def read_rows(path=None):
    paths = (path,) if path else sorted(p for p in Path(_journal.journal_dir()).iterdir() if p.match("events-*.jsonl"))
    for file in paths:
        for line in file.read_bytes().splitlines():
            try:
                row = _json.loads(line)
            except ValueError:
                row = None
            row = row if isinstance(row, dict) and isinstance(row.get("data"), dict) else None
            if path or (row and row.get("event") in (FINDING_EVENT, LABEL_EVENT)):
                yield row

def key(row): return (row["repo"], row["pr"], row["head"], row.get("data", row)["finding_index"])

def append_findings(rows):
    directory = _journal.journal_dir()
    _os.makedirs(directory, exist_ok=True)
    fd = _os.open(directory, _os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        seen = {(key(row), row["thread"]) for row in read_rows() if row["event"] == FINDING_EVENT}
        rows = {(key(row), row["thread"]): row for row in rows if (key(row), row["thread"]) not in seen}.values()
        added = sum(bool(_journal.emit(FINDING_EVENT, "fail_ledger", **row)) for row in rows)
        return added, len(rows) - added
    finally:
        _os.close(fd)


def journal_verdict(repo, number, head, verdict, gate, ledger, report="", size="ok", prev_lines=None, base=None):
    if verdict in ("PASS", "FAIL", "SPLIT"):
        extra = {"class": failure_class(report, size, prev_lines or {})} if verdict == "FAIL" else {}
        if verdict == "PASS":
            # The gate thread can be gone before the merge and the close land,
            # so the close step reads these lines back instead of the thread.
            extra["lines"] = gate_policy.pass_lines(report, head)
            extra["base"] = base
        model, models = verdict_builder_models(gate["threadId"])
        if model:
            extra["builder_model"] = model
        if models:
            extra["builder_models"] = models
        thread = gate["threadId"]
        key = f"journal-verdict:{thread}:{head}:{verdict}"
        if not DRY and key not in ledger:
            from lane_verdict import verdict_reviewer
            extra.update(verdict_reviewer(thread, report))
        capture_key = f"gate-findings:{repo}#{number}:{head}:{thread}"
        if verdict == "FAIL" and not DRY and capture_key not in ledger:
            from lane_verdict import append_findings, findings
            prs = SNAPSHOT.get("repos", {}).get(repo, {}).get("prs", [])
            ref = next((re.search(r"\bRefs #(\d+)", pr.get("body") or "") for pr in prs if pr["number"] == number), None)
            source = dict(repo=repo, pr=number, head=head, thread=thread,
                          ticket=int(ref[1]) if ref else None, ts=time.time(), data=extra)
            try:
                settings = CFG.get(repo, {})
                checkout = os.path.expanduser(settings.get("checkout") or "") if gate_policy.gate_writes_tests(repo, settings) else None
                rows = list(findings(source, report, at_verdict=True, test_checkout=checkout))
                _, missed = append_findings(rows)
            except OSError:
                print(f"fail ledger: {repo}#{number} {head} journal unavailable")
            else:
                if missed:
                    print(f"fail ledger: {repo}#{number} {head} skipped={missed}")
                else:
                    ledger[capture_key] = "recorded"
        journal_once("gate_verdict", repo, number, head, ledger, key,
                     thread=thread, kind="gate", verdict=verdict, **extra)
    if verdict == "PASS" or (verdict == "FAIL" and capture_key in ledger):
        settle_read_gate(thread, ledger)


def settle_read_gate(thread, ledger):
    key = f"gate-settled:{thread}"
    if not DRY and key not in ledger and settle_dead_run(thread):
        ledger[key] = "settled"


def gate_score_on(repo, number):
    if not journal.factory_experiments():
        return False
    pr = open_prs(repo).get(number) or read_json(["gh", "pr", "view", str(number), "-R", repo, "--json", "body"])
    found = re.search(r"\bRefs #(\d+)", pr.get("body") or "")
    return bool(found) and journal.assigned_arm(repo, found[1], gate=True) == "treatment" \
        and journal.treatment_names("treatment", "gate", "score2")


def second_pass(reply, repo, number, head, thread, ledger):
    key = f"score2:{thread}"

    def call(prompt):
        if key in ledger:
            return ledger[key]
        try:
            answer = gate_score.pi_call(prompt)
        except (OSError, subprocess.SubprocessError):
            answer = ""
        if not DRY:
            ledger[key] = answer or "failed"
        return answer

    if gate_score.findings_of(reply) is None:
        journal_once(gate_score.MISSING, repo, number, head, ledger, f"journal-{gate_score.MISSING}:{thread}", thread=thread)
    scored, dropped = gate_score.score_findings(reply, call)
    if dropped:
        journal_once("gate_score_dropped", repo, number, head, ledger, f"journal-{key}", thread=thread, dropped=dropped)
    return scored


def vote_wait_start(finished, key, ledger, reader=None):
    from lane_merge import job_query

    def updated_at(thread):
        if reader is None:
            return reply_updated_at(thread)
        items = reader(job_query(thread, 80, view="messages", maxCharsPerItem=1), {}).get("items") or []
        return next((item.get("updatedAt") for item in reversed(items) if item.get("type") == "assistant_message"), None)

    stamps = [e for e in (gate_vote.replied_epoch(updated_at(t)) for t in finished) if e is not None]
    if stamps:
        return min(stamps)
    if f"vote-wait:{key}" not in ledger and not DRY:
        ledger[f"vote-wait:{key}"] = time.time()
    return ledger.get(f"vote-wait:{key}", time.time())


def gate_verdict(repo, number, head, base, ledger):
    from functools import cache
    from lane_merge import job_query, runner_reader

    receipts = json.loads(Path(RECEIPTS).read_text(encoding="utf-8")) if os.path.exists(RECEIPTS) else {}
    key = f"gate:{repo}#{number}:{head}"
    settings = CFG.get(repo, {})
    guarded = _PASS_CFG.get(None) is not None and gate_policy.check_records_required(repo, settings)
    launched = receipts.get(key)
    voters = gate_vote.vote_threads(receipts, key, base=base if guarded else None)
    current = launched or next(iter(voters), None)
    if not current:
        return "absent", None, ""
    gate = {"threadId": current}
    ballots = [current, *[thread for thread in voters if thread != current]]
    waiting = not launched or len(ballots) < receipts.get(f"voters:{current}", 1)
    runner_read = runner_reader(run, COORDQ, thread_gone)
    read = runner_read or read_thread

    def in_flight(thread):
        return gate_in_flight(thread, read) if runner_read else gate_in_flight(thread)

    def missing(thread):
        return read(job_query(thread), None) is None if runner_read else thread_missing(thread)

    unfinished = [thread for thread in ballots if in_flight(thread)]
    finished = [thread for thread in ballots if thread not in unfinished]
    voted = len(ballots) > 1 or waiting
    if (unfinished or waiting) and not (voted and finished and gate_vote.overdue(vote_wait_start(finished, key, ledger, runner_read))):
        return "running", gate, ""

    passing_checks = cache(lambda: gate_receipt_names(repo, number, head, settings))

    def passes(text):
        # A prompt change merges on its verdict like any other change
        # (Refs #1296), so it needs the same complete PASS: a reply that
        # skips the PROVIDES line authorizes no merge here.
        return complete_pass(text, head) and (not guarded or (
            gate_policy.check_record_count(text, head) and gate_policy.check_record_count(text, head, passing_checks())
        ))

    def recorded(gate):
        row = gate_policy.recorded_pass(repo, number, head, base)
        return row if row and (row["thread"] or gate) == gate and passes(row["reply"]) else None

    writes_tests = gate_policy.gate_writes_tests(repo, CFG.get(repo, {}))

    @cache
    def review_reply(thread):
        if not writes_tests and not runner_read:
            return last_reply(thread)
        query = job_query(thread, 80, view="messages", maxCharsPerItem=12000)
        items = read(query, {}).get("items") or []
        item = next((i for i in reversed(items)
                     if i.get("type") in {"assistant_message", "error", "run_error", "provider_error"}), {})
        item_id, offset, pieces = item.get("itemId"), 0, []
        for _ in range(12):
            pieces.append(item.get("text") or item.get("message") or "")
            if not writes_tests or not item.get("textTruncated"):
                return "".join(pieces).rstrip()
            next_offset = item.get("nextTextOffset")
            if not item_id or type(next_offset) is not int or next_offset <= offset:
                break
            offset = next_offset
            pages = read({**query, "itemId": item_id, "textOffset": offset, "limit": 1}, {}).get("items") or []
            if not pages or pages[0].get("itemId") != item_id:
                break
            item = pages[0]
        return ""

    reports = list(map(review_reply, finished)) if voted else [review_reply(current)]
    valid_reports = [r if gate_policy.verdict(r) in ("PASS", "FAIL") else "" for r in reports] if voted else reports
    reply = (gate_vote.merge_reports(valid_reports, head, check_names=passing_checks() if guarded else None)
             if voted else reports[0])

    def outcome(text):
        if guarded and gate_policy.minor_only_pass(text, head) and not passes(text):
            return None
        return read_verdict(text)[0]

    primary = outcome(reply)
    if primary == "FAIL" and gate_score_on(repo, number):
        scored = second_pass(reply, repo, number, head, current, ledger)
        if not guarded or outcome(scored) in ("FAIL", "CONFLICT") or passes(scored):
            reply, primary = scored, outcome(scored)
    others = sorted({v for k, v in receipts.items() if k.startswith(key + ":") and v != current
                     and receipts.get(f"base:{v}") == base})
    if primary == "FAIL" and not passes(reply):
        # Voters that went away are not a FAIL: the record this lane wrote
        # for this exact head and base is what it merged on.
        row = recorded(current) if voted and not any(reports) and missing(current) else None
        if not row:
            return "FAIL", gate, reply
        gate, reply = {"threadId": row["thread"] or current}, row["reply"]
    elif primary == "CONFLICT":
        return "SPLIT", gate, reply

    if not passes(reply):
        finished = next((t for t in others if not in_flight(t) and passes(review_reply(t))), None)
        if finished is None:
            if guarded and (active := next((t for t in others if in_flight(t)), None)):
                return "running", {"threadId": active}, ""
            # The thread died after it passed: the journal row for this head
            # is the verdict the lane itself read and merged on.
            row = recorded(current) if missing(current) else None
            if not row:
                return "none", gate, reply
            gate, reply = {"threadId": row["thread"] or current}, row["reply"]
        else:
            others.append(current)
            others.remove(finished)
            current, gate, reply = finished, {"threadId": finished}, review_reply(finished)
    if receipts.get(f"base:{current}") != base:
        return "absent", None, ""
    for thread in others:
        if in_flight(thread):
            return "running", {"threadId": thread}, ""
    if any(outcome(review_reply(thread)) in ("FAIL", "CONFLICT") and not passes(review_reply(thread)) for thread in others):
        return "SPLIT", gate, reply
    return "PASS", gate, reply


def gate_split_decision(repo, number, head):
    key = CFG[repo]["key"]
    item = {"id": f"lane-gate-split-{key}-{number}", "group": "Coordinator", "kind": "action",
            "title": (f"{key}-{number} has a gate PASS and a gate FAIL on head {head[:8]}. "
                      "Nothing merged: read both reports and merge it or send it back."),
            "why": ("Two gates reviewed the same head and disagreed, so the lane does not merge on the "
                    "PASS. If the FAIL is wrong, merge it yourself pinned to this head.")}
    if DRY:
        return f"DRY #{number}: gate PASS and FAIL on one head, one decisions item"
    publish_decision(item)
    return f"#{number}: gate PASS and FAIL on head {head[:8]}, no merge, decisions item raised"
