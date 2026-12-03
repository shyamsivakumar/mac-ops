import fcntl
import hashlib
import json
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import gh_gateway
import journal
from gh_gateway import _atomic_write as write_atomic
from lane_verdict import FINDING_EVENT, LOCATION, read_rows
from pr_refs import pr_ticket_refs

MARKER = re.compile(r"<!-- gym:([0-9a-f]{64}) -->")
RECORD_URL = re.compile(r"https://(?:api[.])?github[.]com/(?:repos/)?([\w.-]+/[\w.-]+)/(issues|pulls?)/(\d+)")
CANARY, PROPOSED, EARLY_END = "canary_verdict", "gym_proposed", "run_early_end"

def cache_rows(root):
    etag = root / "etag"
    paths = [*root.iterdir(), *(etag.iterdir() if etag.exists() else ())]
    for path in sorted(paths):
        if not re.fullmatch(r"[0-9a-f]{64}", path.name):
            continue
        payload = json.loads(json.loads(path.read_text(encoding="utf-8"))["stdout"])
        pages = payload.get("items", [payload]) if isinstance(payload, dict) else payload
        for page in pages if isinstance(pages, list) else ():
            yield from (row for row in (page if isinstance(page, list) else [page]) if isinstance(row, dict))

def cached_fingerprints(merge_repos):
    cutoff = (datetime.now(timezone.utc) - timedelta(days=14)).strftime("%Y-%m-%dT%H:%M:%SZ")
    issues, landed, seen = {}, set(), set()
    for row in cache_rows(gh_gateway.CACHE_DIR):
        body = row.get("body") or ""
        url = RECORD_URL.fullmatch(row.get("html_url") or row.get("url") or "")
        state = row.get("state") or ""
        if row.get("mergedAt") or row.get("merged_at") or state == "MERGED" or (row.get("pull_request") or {}).get("merged_at"):
            repo = url[1] if url else merge_repos.get((row.get("number"), row.get("headRefOid")))
            seen.update(MARKER.findall(body))
            if repo:
                landed.update((repo.lower(), int(n)) for n in pr_ticket_refs(row.get("title"), body, repo))
        elif url and url[2] == "issues" and state.lower() in ("open", "closed") and "pull_request" not in row:
            key = (url[1].lower(), int(url[3]))
            stamp = row.get("updated_at") or row.get("updatedAt") or row.get("closed_at") or row.get("closedAt") or ""
            if key not in issues or stamp > issues[key][0]:
                issues[key] = (stamp, row)
    for key, (_, row) in issues.items():
        if key in landed or row.get("state", "").lower() == "open" or (row.get("closed_at") or row.get("closedAt") or "") >= cutoff:
            seen.update(MARKER.findall(row.get("body") or ""))
    return seen

def candidates(rows, day):
    groups = {}
    for row in rows:
        source, data = row["event"], row["data"]
        finding = data.get("fingerprint") if source == FINDING_EVENT else None
        if source == CANARY and (data.get("known"), data.get("returned")) in (("PASS", "FAIL"), ("FAIL", "PASS")):
            finding = json.dumps([row.get(k) for k in ("repo", "pr", "head", "model")] +
                                 [data.get(k) for k in ("provider", "known", "returned")])
        if source == EARLY_END:
            finding = data.get("signature")
        head = data.get("run") if source == EARLY_END else row.get("head")
        if isinstance(finding, str) and finding not in ("", "unreadable") and isinstance(head, str) and head:
            groups.setdefault((source, finding), {}).setdefault(head, row)
    for (source, finding), heads in groups.items():
        if len(heads) < {FINDING_EVENT: 2, EARLY_END: 3}.get(source, 1):
            continue
        fp = hashlib.sha256((source + finding).encode()).hexdigest()
        row = next(iter(heads.values()))
        refs = [{**{k: r.get(k) for k in ("repo", "pr", "head", "thread", "ts")},
                 ("run" if source == EARLY_END else "finding_index"): (key if source == EARLY_END else r["data"].get("finding_index"))} for key, r in heads.items()]
        title, test = (("Investigate a judge canary mismatch", "judge_canary") if source == CANARY else
                       ("Prevent a recurring gate finding", "fail_ledger"))
        if source == EARLY_END:
            title, test = f"Investigate recurring early ends ({finding})", "early_end_events"
        locations = [set(LOCATION.findall(r["data"].get("text") or "")) for r in heads.values()]
        files = max(len({location.partition(":")[0] for location in points}) for points in locations)
        size = dict(runtime_lines=35 * max(1, *map(len, locations)), files=max(1, files))
        design = size["runtime_lines"] > 150 or size["files"] > 3
        yield dict(fp=fp, day=day, source=source, evidence_refs=refs,
                   draft_title=(f"{title} ({fp[:12]})" if source == EARLY_END else
                                f"{title} from {row['repo']}#{row['pr']} ({fp[:12]})"),
                   draft_proof_command=f"python3 -m unittest tests.test_{test}_proof", size_guess=size,
                   type="design" if design else "standard", deliverable="best-of-25 plan" if design else "regression proof and fix")

def run(day):
    fd = None
    home = Path.home()
    switch = home / ".coordinator/gym.json"
    path = home / ".local/state/coordinator/gym/proposals.jsonl"
    try:
        mode = json.loads(switch.read_text(encoding="utf-8")).get("mode") if switch.exists() else "off"
        if mode != "shadow":
            if mode != "off":
                print(f"GYM {day} off (unsupported mode)")
            return
        root = Path(os.environ.get("COORD_JOURNAL_DIR") or Path(journal.DEFAULT_DIR).expanduser())
        fd = os.open(root, os.O_RDONLY)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        rows = [r for p in sorted(root.iterdir()) if p.match("events-????-??.jsonl")
                for r in read_rows(p) if r and r.get("event") in {FINDING_EVENT, CANARY, EARLY_END, "merged", PROPOSED}]
        old = {r["fp"]: r for r in map(json.loads, path.read_text(encoding="utf-8").splitlines())} if path.exists() else {}
        known = old | {r["data"]["fp"]: r["data"]["proposal"] for r in rows if r["event"] == PROPOSED}
        merged = {(r["pr"], r["head"]): r["repo"] for r in rows if r["event"] == "merged"}
        seen = cached_fingerprints(merged) | known.keys()
        offers = list(candidates(rows, day))
        fresh = [r for r in offers if r["fp"] not in seen]
        budget = max(0, 3 - sum(r["day"] == day for r in known.values()))
        if not switch.exists() or json.loads(switch.read_text(encoding="utf-8")).get("mode") != "shadow":
            print(f"GYM {day} off")
            return
        added = 0
        for proposal in fresh[:budget]:
            if not journal.emit(PROPOSED, "gym", fp=proposal["fp"], source=proposal["source"], proposal=proposal):
                raise OSError("proposal journal write failed")
            known[proposal["fp"]] = proposal
            added += 1
        if len(known) > len(old) and not write_atomic(path, "".join(json.dumps(r) + "\n" for r in known.values())):
            raise OSError("proposal publish failed")
        print(f"GYM {day} proposals={added} duplicates={len(offers) - len(fresh)} capped={len(fresh[budget:])}")
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
        print(f"GYM {day} skipped ({type(exc).__name__})")
    finally:
        if fd is not None:
            os.close(fd)
