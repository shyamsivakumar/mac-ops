import argparse
import csv
import json
import re
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timezone
from pathlib import Path
import journal

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "overnight"))
from lane_verdict import FINDING_EVENT, LABEL_EVENT, MODES, append_findings, findings, key, read_rows

def thread_findings(source):
    args = {"threadId": source.get("thread"), "view": "messages", "limit": 20, "maxCharsPerItem": 20000}
    try:
        output = subprocess.check_output(["t3mcp", "call", "t3_thread_read", json.dumps(args)], stderr=subprocess.DEVNULL, timeout=10)
        items = sorted(json.loads(output)["items"], key=lambda item: item["position"])
        messages = {item["type"]: item.get("text") or "" for item in items if not item.get("textTruncated")}
        brief, report = messages.get("user_message", ""), messages.get("assistant_message", "")
        heads = set(re.findall(r"(?im)^[*` ]*(?:CHECK|PROVIDES): *(?:FAIL|PASS) ([0-9a-f]{40})\b", report))
        if heads - {source["head"]} or source["head"] not in brief + report:
            return []
        ticket = re.search(rf"\bTask:\s+https://github\.com/{re.escape(source['repo'])}/issues/(\d+)\b", brief)
        return list(findings({**source, "ticket": source.get("ticket") or (int(ticket[1]) if ticket else None)}, report))
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError, AttributeError):
        return []
def backfill():
    start = (datetime.now(timezone.utc).date() - date(1970, 1, 1)).days * 86400
    rows = list(read_rows(Path(journal.journal_path(start))))
    sources = [r for r in rows if r and r.get("event") == "gate_verdict" and r["data"].get("verdict") == "FAIL"
               and isinstance(r.get("ts"), (int, float)) and start <= r["ts"] < start + 86400]
    with ThreadPoolExecutor(max_workers=8) as pool:
        batches = list(pool.map(thread_findings, sources))
    added, missed = append_findings(row for batch in batches for row in batch)
    print(f"verdicts={len(sources)} added={added} skipped={rows.count(None) + batches.count([]) + missed}")

def labels(file):
    rows = list(csv.DictReader(file.read_text(encoding="utf-8").splitlines()))
    valid = [dict(repo=r["repo"], pr=int(r["pr"]), head=r["head"], finding_index=int(r["finding_index"]), mode=r["mode"])
             for r in rows if r.get("mode") in MODES and re.fullmatch(r"[\w.-]+/[\w.-]+", r.get("repo") or "")
             and re.fullmatch(r"[0-9a-f]{40}", r.get("head") or "")
             and all(re.fullmatch(r"[1-9][0-9]*", r.get(k) or "") for k in ("pr", "finding_index"))]
    added = sum(bool(journal.emit(LABEL_EVENT, "fail_ledger", **row)) for row in valid)
    print(f"added={added} skipped={len(rows) - added}")
def repeats(since):
    rows = list(read_rows())
    labels = {key(r): r["data"]["mode"] for r in rows if r["event"] == LABEL_EVENT}
    groups = {}
    for row in rows:
        if row["event"] == FINDING_EVENT and datetime.fromtimestamp(row["data"]["observed_at"], timezone.utc).date() >= since:
            data = row["data"]
            groups.setdefault(data["fingerprint"], {})[key(row)[:3]] = labels.get(key(row), data["mode"])
    recurring = {fingerprint: heads for fingerprint, heads in groups.items() if len(heads) > 1}
    output = (dict(fingerprint=fp, count=len(heads), occurrences=[(*k, mode) for k, mode in heads.items()])
              for fp, heads in sorted(recurring.items()))
    print(*(json.dumps(group) for group in output), f"repeats={len(recurring)}", sep="\n")

def main():
    parser = argparse.ArgumentParser(description="Query and backfill gate findings in the coordinator journal.")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("backfill")
    commands.add_parser("label").add_argument("file", type=Path)
    commands.add_parser("repeats").add_argument("--since", type=date.fromisoformat, default=date(1970, 1, 1))
    args = vars(parser.parse_args())
    try:
        {"backfill": backfill, "label": labels, "repeats": repeats}[args.pop("command")](**args)
    except (OSError, UnicodeError, csv.Error):
        parser.exit(1, "skipped=1 (journal or label file unreadable)\n")

if __name__ == "__main__": main()
