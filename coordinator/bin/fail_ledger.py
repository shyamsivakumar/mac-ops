import argparse
import csv
import fcntl
import hashlib
import json
import os
import re
import subprocess
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path

import gate_policy
import journal

FINDING = re.compile(r"^\s*(?:[-*>] +|\d+[.)] +)?(?:#{1,6} +)?\**\[?(critical|major|minor)\b"
                     r"(?:\]|\*+|[ \t]*(?:\d+[.:)]|[:.,—–·-]|(?=\()))[ \t]*\**[ \t]*", re.I | re.M)
END = re.compile(r"\n(?:[ \t]*\n|[ \t]*(?:#{1,6} |(?:CHECK|PROVIDES|VERDICT):))", re.I)
LOCATION = re.compile(r"[\w./-]+:\d+(?::\d+)?(?:[,–-]\d+)*")
REFUSALS = {
    "SIZE_CAP": r"\bover (?:the )?(?:size|line|file) cap\b|\b(?:exceeds?|against) (?:the )?(?:strict )?(?:\d+[- ](?:runtime |code )?(?:lines?|files?)|size) (?:cap|limit)\b",
    "ROUND_CAP": r"\breached the (?:gate )?round cap\b|\bround cap (?:reached|exhausted)\b",
    "PROOF_RECEIPT": r"\b(?:missing|invalid) (?:check )?proof receipt\b|\bproof receipt (?:is (?:missing|invalid|stale)|names the wrong head)\b",
    "POLICY_SCOPE": r"\bout-of-scope (?:edits?|runtime changes?)\b|\boutside (?:the |this )?(?:ticket(?:'s)? |declared |allowed )scope\b|\bscope check refused\b",
}
MODES = {*REFUSALS, "LOGIC_STATE", "LOGIC_WRONG_RESULT", "CLAIM_UNMET", "PROOF_GAP", "unlabeled"}
FINDING_EVENT, LABEL_EVENT = "gate_finding", "gate_finding_label"


def findings(source, report):
    block, outcome = gate_policy.parse_verdict(report), gate_policy.verdict(report)
    if (block or {}).get("verdict", outcome) != "FAIL" or outcome == "PASS":
        return
    parts = FINDING.split(report)
    records = ((entry["severity"], entry["text"]) for entry in block["findings"]) if block else (
        (parts[i], END.split(parts[i + 1], maxsplit=1)[0]) for i in range(1, len(parts), 2))
    for index, (severity, text) in enumerate(records, 1):
        severity, text = severity.lower(), text.strip()
        if severity not in {"critical", "major", "minor"} or not text:
            continue
        plain = LOCATION.sub(" ", re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text))
        fingerprint = hashlib.sha256(" ".join(re.findall(r"\w+", plain.casefold())).encode()).hexdigest()
        mode = next((name for name, pattern in REFUSALS.items() if re.search(pattern, plain, re.I)), "unlabeled")
        yield {**{k: source.get(k) for k in ("repo", "pr", "head", "thread", "ticket")}, "finding_index": index,
               "severity": severity, "text": text, "fingerprint": fingerprint,
               "mode": mode, "reason": source["data"].get("class"), "observed_at": source["ts"]}


def read_rows(path):
    with path.open("rb") as handle:
        for line in handle:
            try:
                row = json.loads(line)
            except ValueError:
                row = None
            yield row if isinstance(row, dict) and isinstance(row.get("data"), dict) else None


def ledger_rows():
    return [row for path in sorted(Path(journal.journal_dir()).iterdir()) if path.match("events-*.jsonl")
            for row in read_rows(path) if row and row.get("event") in (FINDING_EVENT, LABEL_EVENT)]


def key(row):
    return (row["repo"], row["pr"], row["head"], row.get("data", row)["finding_index"])


def append(rows, event=FINDING_EVENT):
    fd = os.open(journal.journal_dir(), os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        if event == FINDING_EVENT:
            seen = {(key(row), row["thread"]) for row in ledger_rows() if row["event"] == FINDING_EVENT}
            rows = {(key(row), row["thread"]): row for row in rows if (key(row), row["thread"]) not in seen}.values()
        added = sum(bool(journal.emit(event, "fail_ledger", **row)) for row in rows)
        return added, len(rows) - added
    finally:
        os.close(fd)


def thread_findings(source):
    args = {"threadId": source.get("thread"), "view": "messages", "limit": 20, "maxCharsPerItem": 20000}
    try:
        result = subprocess.run(["t3mcp", "call", "t3_thread_read", json.dumps(args)],
                                capture_output=True, check=True, timeout=10)
        items = sorted(json.loads(result.stdout)["items"], key=lambda item: item["position"])
        messages = {item["type"]: item["text"] for item in items
                    if isinstance(item.get("text"), str) and not item.get("textTruncated")}
        brief, report = messages.get("user_message", ""), messages.get("assistant_message", "")
        heads = re.findall(r"(?im)^[*` ]*(?:CHECK|PROVIDES): *(?:FAIL|PASS) ([0-9a-f]{40})\b", report)
        if (heads and set(heads) != {source["head"]}) or source["head"] not in brief + report:
            return []
        ticket = re.search(rf"\bTask:\s+https://github\.com/{re.escape(source['repo'])}/issues/(\d+)\b", brief)
        return list(findings({**source, "ticket": source.get("ticket") or (int(ticket[1]) if ticket else None)}, report))
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError, AttributeError):
        return []


def backfill():
    start = int(time.time()) // 86400 * 86400
    rows = list(read_rows(Path(journal.journal_path(start))))
    sources = [r for r in rows if r and r.get("event") == "gate_verdict" and r["data"].get("verdict") == "FAIL"
               and isinstance(r.get("ts"), (int, float)) and start <= r["ts"] < start + 86400]
    with ThreadPoolExecutor(max_workers=8) as pool:
        batches = list(pool.map(thread_findings, sources))
    added, missed = append([row for batch in batches for row in batch])
    print(f"verdicts={len(sources)} added={added} skipped={rows.count(None) + batches.count([]) + missed}")


def labels(path):
    with path.open(newline="", encoding="utf-8") as handle:
        rows = list(csv.DictReader(handle))
    valid = [dict(repo=r["repo"], pr=int(r["pr"]), head=r["head"], finding_index=int(r["finding_index"]), mode=r["mode"])
             for r in rows if r.get("mode") in MODES and re.fullmatch(r"[\w.-]+/[\w.-]+", r.get("repo") or "")
             and re.fullmatch(r"[0-9a-f]{40}", r.get("head") or "")
             and all(re.fullmatch(r"[1-9][0-9]*", r.get(k) or "") for k in ("pr", "finding_index"))]
    added, missed = append(valid, LABEL_EVENT)
    print(f"added={added} skipped={len(rows) - len(valid) + missed}")


def repeats(since):
    rows = ledger_rows()
    labels = {key(r): r["data"]["mode"] for r in rows if r["event"] == LABEL_EVENT}
    groups = defaultdict(dict)
    for row in rows:
        if row["event"] == FINDING_EVENT and row["data"]["observed_at"] >= since:
            data = row["data"]
            groups[data["fingerprint"]].setdefault(key(row)[:3], dict(
                repo=row["repo"], pr=row["pr"], head=row["head"], ticket=row["ticket"],
                text=data["text"], mode=labels.get(key(row), data["mode"])))
    recurring = {fingerprint: list(heads.values()) for fingerprint, heads in groups.items() if len(heads) > 1}
    for fingerprint, occurrences in sorted(recurring.items()):
        print(json.dumps(dict(fingerprint=fingerprint, count=len(occurrences), occurrences=occurrences)))
    print(f"repeats={len(recurring)}")


def main():
    parser = argparse.ArgumentParser(description="Query and backfill gate findings in the coordinator journal.")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("backfill")
    commands.add_parser("label").add_argument("file", type=Path)
    commands.add_parser("repeats").add_argument("--since", type=date.fromisoformat, default=date(1970, 1, 1))
    args = parser.parse_args()
    try:
        if args.command == "backfill":
            return backfill()
        if args.command == "label":
            return labels(args.file)
        return repeats((args.since - date(1970, 1, 1)).days * 86400)
    except (OSError, UnicodeError, csv.Error):
        parser.exit(1, "skipped=1 (journal or label file unreadable)\n")


if __name__ == "__main__":
    raise SystemExit(main())
