"""lane_verdict: moved from lane_driver.py (split part 2, pure move). Runs in lane_driver's namespace."""
import fcntl, json as _json, os as _os, re as _re
from pathlib import Path
from typing import TYPE_CHECKING
import gate_policy as _gate_policy, journal as _journal

if TYPE_CHECKING:
    from lane_driver import (  # noqa: F401
        CFG, DRY, FINDING_CLASSES, OVER_CAP_FILES, OVER_CAP_LINES, QUEUE,
        RECEIPTS, SIZE_BLOCKER, SNAPSHOT, api_json_pages, complete_pass, gate_policy,
        gate_score, gate_vote, issue_record, journal, journal_once, json,
        last_reply, open_prs, os, publish_decision, re, read_json,
        read_thread, read_verdict, reply_updated_at, settle_dead_run, subprocess, thread_missing,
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


def gate_in_flight(thread_id):
    status = (read_thread({"threadId": thread_id, "limit": 1}, {}).get("thread") or {}).get("status")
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


FINDING = _re.compile(r"^\s*(?:[-*>] +|\d+[.)] +)?(?:#{1,6} +)?\**\[?(critical|major|minor)\b"
                     r"(?:\]|\*+|[ \t]*(?:\d+[.:)]|[:.,—–·-]|(?=\(|$)))[ \t]*\**[ \t]*", _re.I | _re.M)
END = _re.compile(r"\n[ \t]*(?:#{1,6} |(?:CHECK|PROVIDES|VERDICT):)", _re.I)
LOCATION = _re.compile(r"[\w./-]+:\d+(?::\d+)?(?:[,–-]\d+)*")
REFUSALS = {
    "SIZE_CAP": r"\bover (?:the )?(?:size|line|file) cap\b|\b(?:exceeds?|against) (?:the )?(?:strict )?(?:\d+[- ](?:runtime |code )?(?:lines?|files?)|size) (?:cap|limit)\b",
    "ROUND_CAP": r"\breached the (?:gate )?round cap\b|\bround cap (?:reached|exhausted)\b",
    "PROOF_RECEIPT": r"\b(?:missing|invalid) (?:check )?proof receipt\b|\bproof receipt (?:is (?:missing|invalid|stale)|names the wrong head)\b",
    "POLICY_SCOPE": r"\bout-of-scope (?:edits?|runtime changes?)\b|\boutside (?:the |this )?(?:ticket(?:'s)? |declared |allowed )scope\b|\bscope check refused\b",
}
MODES = {*REFUSALS, "LOGIC_STATE", "LOGIC_WRONG_RESULT", "CLAIM_UNMET", "PROOF_GAP", "unlabeled"}
FINDING_EVENT, LABEL_EVENT = "gate_finding", "gate_finding_label"
def findings(source, report):
    block, outcome = _gate_policy.parse_verdict(report), _gate_policy.verdict(report)
    if (block or {}).get("verdict", outcome) != "FAIL" or outcome == "PASS":
        return
    parts = FINDING.split(report)
    sections = [END.split(part.lstrip(), maxsplit=1)[0] for part in parts[2::2]]
    records = ((r["severity"], r["text"]) for r in block["findings"]) if block else (
        (parts[2 * i + 1], text) for i, section in enumerate(sections)
        for text in (_re.split(r"(?m)^[ \t]*(?:[-*]|\d+[.)]) +", section) if parts[2 * i + 2].startswith("\n")
                     else _re.split(r"\n[ \t]*\n", section, maxsplit=1)[:1]))
    entries = ((severity.lower(), text.strip()) for severity, text in records)
    entries = ((severity, text) for severity, text in entries
               if severity in {"critical", "major", "minor"} and text.casefold().strip(".*_ ") not in {"", "none", "n/a", "no findings"})
    for index, (severity, text) in enumerate(entries, 1):
        plain = LOCATION.sub(" ", _re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text))
        fingerprint = " ".join(_re.findall(r"\w+", plain.casefold()))
        mode = next((name for name, pattern in REFUSALS.items() if _re.search(pattern, plain, _re.I)), "unlabeled")
        yield {**{k: source.get(k) for k in ("repo", "pr", "head", "thread", "ticket")}, "finding_index": index,
               "severity": severity, "text": text, "fingerprint": fingerprint,
               "mode": mode, "reason": source["data"].get("class"), "observed_at": source["ts"]}
def read_rows(path=None):
    paths = (path,) if path else sorted(p for p in Path(_journal.journal_dir()).iterdir() if p.match("events-*.jsonl"))
    events = ("gate_verdict",) if path else (FINDING_EVENT, LABEL_EVENT)
    base = {"repo": str, "pr": int, "head": str, "thread": str}
    fields = base | ({"ts": (int, float)} if path else {"finding_index": int, "mode": str})
    for file in paths:
        for line in file.read_bytes().splitlines():
            if not path and b'"gate_finding' not in line: continue
            try:
                row = _json.loads(line)
                event, data = row["event"], row["data"]
                if event not in events or path and data.get("verdict") != "FAIL": continue
                required = fields | {"fingerprint": str, "observed_at": (int, float)} if event == FINDING_EVENT else fields
                stamp = (row.get("ts") if path else data.get("observed_at")) if event != LABEL_EVENT else 0
                valid = _journal._valid_ts(stamp) and all(isinstance((data | row).get(k), cls) for k, cls in required.items())
                yield row if valid else None
            except (ValueError, TypeError, KeyError, AttributeError):
                yield None

def key(row): return tuple(str(row.get(k)) for k in ("repo", "pr", "head")) + (str(row.get("data", row).get("finding_index")),)

def append_findings(rows):
    fd = _os.open(_journal.journal_dir(), _os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        stored = list(read_rows())
        seen = {(key(row), row["thread"]) for row in stored if row and row["event"] == FINDING_EVENT}
        rows = {(key(row), row["thread"]): row for row in rows if (key(row), row["thread"]) not in seen}.values()
        added = sum(bool(_journal.emit(FINDING_EVENT, "fail_ledger", **row)) for row in rows)
        return added, len(rows) - added + stored.count(None)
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
        key = f"journal-verdict:{gate['threadId']}:{head}:{verdict}"
        journal_once("gate_verdict", repo, number, head, ledger, key,
                     thread=gate["threadId"], kind="gate", verdict=verdict, **extra)
        if verdict == "FAIL" and not DRY and report:
            from lane_verdict import append_findings, findings
            prs = SNAPSHOT.get("repos", {}).get(repo, {}).get("prs", [])
            ref = next((re.search(r"\bRefs #(\d+)", pr.get("body") or "") for pr in prs if pr["number"] == number), None)
            source = dict(repo=repo, pr=number, head=head, thread=gate["threadId"],
                          ticket=int(ref[1]) if ref else None, ts=time.time(), data=extra)
            try:
                _, skipped = append_findings(findings(source, report))
            except OSError: skipped = 1
            if skipped: print(f"fail ledger: {repo}#{number} {head} skipped={skipped}")
    if verdict in ("PASS", "FAIL"):
        settle_read_gate(gate["threadId"], ledger)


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


def vote_wait_start(finished, key, ledger):
    stamps = [e for e in (gate_vote.replied_epoch(reply_updated_at(t)) for t in finished) if e is not None]
    if stamps:
        return min(stamps)
    if f"vote-wait:{key}" not in ledger and not DRY:
        ledger[f"vote-wait:{key}"] = time.time()
    return ledger.get(f"vote-wait:{key}", time.time())


def gate_verdict(repo, number, head, base, ledger):
    receipts = json.load(open(RECEIPTS)) if os.path.exists(RECEIPTS) else {}
    key = f"gate:{repo}#{number}:{head}"
    launched = receipts.get(key)
    voters = gate_vote.vote_threads(receipts, key)
    current = launched or next(iter(voters), None)
    if not current:
        return "absent", None, ""
    gate = {"threadId": current}
    ballots = [current, *[thread for thread in voters if thread != current]]
    waiting = not launched or len(ballots) < receipts.get(f"voters:{current}", 1)
    unfinished = [thread for thread in ballots if gate_in_flight(thread)]
    finished = [thread for thread in ballots if thread not in unfinished]
    voted = len(ballots) > 1 or waiting
    if (unfinished or waiting) and not (voted and finished and gate_vote.overdue(vote_wait_start(finished, key, ledger))):
        return "running", gate, ""

    def passes(text):
        # A prompt change merges on its verdict like any other change
        # (Refs #1296), so it needs the same complete PASS: a reply that
        # skips the PROVIDES line authorizes no merge here.
        return complete_pass(text, head)

    def recorded(gate):
        row = gate_policy.recorded_pass(repo, number, head, base)
        return row if row and (row["thread"] or gate) == gate and passes(row["reply"]) else None

    reports = list(map(last_reply, finished)) if voted else [last_reply(current)]
    valid_reports = [r if gate_policy.verdict(r) in ("PASS", "FAIL") else "" for r in reports] if voted else reports
    reply = gate_vote.merge_reports(valid_reports, head) if voted else reports[0]
    primary = read_verdict(reply)[0]
    if primary == "FAIL" and gate_score_on(repo, number):
        reply = second_pass(reply, repo, number, head, current, ledger)
        primary = read_verdict(reply)[0]
    others = sorted({v for k, v in receipts.items() if k.startswith(key + ":") and v != current
                     and receipts.get(f"base:{v}") == base})
    if primary == "FAIL" and not passes(reply):
        # Voters that went away are not a FAIL: the record this lane wrote
        # for this exact head and base is what it merged on.
        row = recorded(current) if voted and not any(reports) and thread_missing(current) else None
        if not row:
            return "FAIL", gate, reply
        gate, reply = {"threadId": row["thread"] or current}, row["reply"]
    elif primary == "CONFLICT":
        return "SPLIT", gate, reply

    if not passes(reply):
        finished = next((t for t in others if not gate_in_flight(t) and passes(last_reply(t))), None)
        if finished is None:
            # The thread died after it passed: the journal row for this head
            # is the verdict the lane itself read and merged on.
            row = recorded(current) if thread_missing(current) else None
            if not row:
                return "none", gate, reply
            gate, reply = {"threadId": row["thread"] or current}, row["reply"]
        else:
            others.append(current)
            others.remove(finished)
            current, gate, reply = finished, {"threadId": finished}, last_reply(finished)
    if receipts.get(f"base:{current}") != base:
        return "absent", None, ""
    for thread in others:
        if gate_in_flight(thread):
            return "running", {"threadId": thread}, ""
    if any(read_verdict(last_reply(thread))[0] in ("FAIL", "CONFLICT") and not passes(last_reply(thread)) for thread in others):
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
