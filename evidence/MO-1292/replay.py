"""Replay the Item K gate rule on merged mac-ops PRs, one Astra thread each.

Usage:
  python3 evidence/MO-1292/replay.py launch <rule-file> <out.json> <pr> [<pr> ...]
  python3 evidence/MO-1292/replay.py collect <out.json>

Read-only: each thread is told to edit, comment, merge and close nothing.
"""
import json
import re
import subprocess
import sys
import uuid

PROJECT = "mcp:a55b7217-1c6b-462c-806f-81c1b9604f33"
REPO = "shyamsivakumar/mac-ops"


def t3(tool, args):
    out = subprocess.run(["t3mcp", "call", tool, json.dumps(args)], capture_output=True, text=True,
                         stdin=subprocess.DEVNULL, timeout=120)
    return json.loads(out.stdout)


def launch(rule, out, prs):
    threads = {}
    for n in prs:
        msg = (f"Gate replay, read-only. Apply ONLY this one rule to {REPO} PR #{n}. Do not judge correctness, "
               f"scope or size. Do not edit, comment, merge or close anything. Read the PR body, its committed "
               f"evidence and its ticket (`gh pr view {n} -R {REPO} --json body,files`, then the `Refs #` issue).\n\n"
               f"{rule}\n\nEnd with exactly one line: `EMPIRICAL: PASS {n}`, or `EMPIRICAL: MINOR {n} <gap>` when the "
               f"rule makes the gap minor, or `EMPIRICAL: FAIL {n} <first unproven claim, under 15 words>`.")
        d = t3("t3_thread_launch", {"projectId": PROJECT, "title": f"Item K replay #{n}",
                                    "modelSelection": {"provider": "codex", "model": "gpt-6.2-astra"},
                                    "message": msg, "clientRequestId": f"k-replay-{n}-{uuid.uuid4().hex[:6]}"})
        threads[str(n)] = d.get("threadId") or (d.get("thread") or {}).get("id")
    json.dump(threads, open(out, "w"), indent=1)


def collect(out):
    rows = []
    for n, tid in json.load(open(out)).items():
        d = t3("t3_thread_read", {"threadId": tid, "limit": 40, "maxCharsPerItem": 8000})
        msgs = [i.get("text", "") for i in d.get("items") or [] if i.get("type") == "assistant_message"]
        found = re.findall(r"EMPIRICAL:\s*(PASS|MINOR|FAIL)\s*#?\d*\s*(.*)", msgs[-1] if msgs else "")
        rows.append((n, found[-1][0] if found else "NONE", found[-1][1].strip() if found else ""))
    for n, verdict, why in rows:
        print(f"| #{n} | {verdict} | {why} |")
    print("FAIL", sum(r[1] == "FAIL" for r in rows), "MINOR", sum(r[1] == "MINOR" for r in rows),
          "PASS", sum(r[1] == "PASS" for r in rows), "of", len(rows))


if __name__ == "__main__":
    if sys.argv[1] == "launch":
        launch(open(sys.argv[2]).read(), sys.argv[3], sys.argv[4:])
    else:
        collect(sys.argv[2])
