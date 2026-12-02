import argparse, csv, json, re, subprocess, sys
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
        messages = (i for i in json.loads(output)["items"] if i["type"] in {"user_message", "assistant_message"})
        reply, *history = sorted(messages, key=lambda item: item["position"], reverse=True)
        if reply["type"] != "assistant_message" or reply.get("textTruncated"): return []
        brief = next((i.get("text") or "" for i in history if i["type"] == "user_message"), "")
        report = reply.get("text") or ""
        heads = set(re.findall(r"(?im)^[*` ]*(?:CHECK|PROVIDES): *(?:FAIL|PASS) ([0-9a-f]{40})\b", report))
        heads.update(re.findall(rf"#{source['pr']} ([0-9a-f]{{40}})\b", brief))
        if heads != {source["head"]}: return []
        ticket = re.search(rf"\bTask:\s+https://github\.com/{re.escape(source['repo'])}/issues/(\d+)\b", brief)
        return list(findings({**source, "ticket": source.get("ticket") or (int(ticket[1]) if ticket else None)}, report))
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError, AttributeError):
        return []
def backfill():
    start = (datetime.now(timezone.utc).date() - date(1970, 1, 1)).days * 86400
    rows = list(read_rows(Path(journal.journal_path(start))))
    sources = [r for r in rows if r and start <= r["ts"] < start + 86400]
    with ThreadPoolExecutor(max_workers=8) as pool:
        batches = list(pool.map(thread_findings, sources))
    added, missed = append_findings(row for batch in batches for row in batch)
    print(f"verdicts={len(sources)} added={added} skipped={rows.count(None) + batches.count([]) + missed}")

def labels(file):
    targets = {}
    for row in read_rows():
        if row and row["event"] == FINDING_EVENT:
            identity = key(row)
            targets[identity] = None if identity in targets else row["thread"]
    rows = list(csv.DictReader(file.read_text(encoding="utf-8").splitlines()))
    added = sum(bool(journal.emit(LABEL_EVENT, "fail_ledger", repo=r["repo"], pr=int(r["pr"]), head=r["head"],
                                  finding_index=int(r["finding_index"]), thread=targets[key(r)], mode=r["mode"]))
                for r in rows if r.get("mode") in MODES and targets.get(key(r)))
    print(f"added={added} skipped={len(rows) - added}")
def repeats(since):
    rows = list(read_rows())
    labels = {(key(r), r["thread"]): r["data"]["mode"] for r in rows if r and r["event"] == LABEL_EVENT}
    groups = {}
    for row in rows:
        if row and row["event"] == FINDING_EVENT and row["data"]["observed_at"] >= (since - date(1970, 1, 1)).days * 86400:
            data = row["data"]
            groups.setdefault(data["fingerprint"], {})[key(row)[:3]] = labels.get((key(row), row["thread"]), data["mode"])
    output = [dict(fingerprint=fp, count=len(heads), occurrences=[(*k, mode) for k, mode in heads.items()])
              for fp, heads in sorted(groups.items()) if len(heads) > 1]
    summary = f"repeats={len(output)}"
    print(*(json.dumps(group) for group in output), summary + (f"\nskipped={rows.count(None)}" if None in rows else ""), sep="\n")

def main():
    parser = argparse.ArgumentParser(description="Query and backfill gate findings in the coordinator journal.")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("backfill")
    commands.add_parser("label").add_argument("file", type=Path)
    commands.add_parser("repeats").add_argument("--since", type=date.fromisoformat, default=date(1970, 1, 1))
    args = vars(parser.parse_args())
    try:
        {"backfill": backfill, "label": labels, "repeats": repeats}[args.pop("command")](**args)
    except (OSError, UnicodeError, csv.Error): parser.exit(1, "skipped=1 (journal or label file unreadable)\n")
if __name__ == "__main__": main()
