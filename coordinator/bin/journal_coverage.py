#!/usr/bin/env python3
"""Journal coverage: GitHub merges vs merged rows; launches vs end/claim rows."""
import argparse, json, subprocess, sys, time
import journal
from merge_watch import LIMIT, MERGE_EV, watched_repos, gh_merged
END_EV = frozenset(("thread_ended", "attempt_ended", "ticket_closed"))
CLAIM_EV = frozenset(("assigned", "ticket_started"))
def summarize(days=3.0, now=None, run=subprocess.run, repos=None):
    now = time.time() if now is None else now
    names = repos if repos is not None else sorted(watched_repos())
    cutoff = now - days * 86400
    since = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(cutoff))
    until = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now))
    rows = [r for r in journal.recent_rows(now) if isinstance(r, dict) and isinstance(r.get("ts"), (int, float)) and not isinstance(r.get("ts"), bool) and cutoff <= r["ts"] <= now]
    exact, any_m, launches, ends, claims = set(), set(), [], set(), set()
    for r in rows:
        repo, pr, thread, item, ev = r.get("repo"), r.get("pr"), r.get("thread"), r.get("item"), r.get("event")
        if ev in MERGE_EV and isinstance(repo, str) and pr is not None:
            key = (repo, int(pr) if str(pr).isdigit() else pr); any_m.add(key)
            if ev == "merged": exact.add(key)
        if ev == "launched": launches.append(r)
        if ev in END_EV:
            if thread: ends.add(("th", thread))
            if item is not None: ends.add(("item", str(item)))
        if ev in CLAIM_EV and item is not None: claims.add(("item", str(item)))
    keys0 = ("github_merges", "merged_rows", "any_merge_rows", "launches", "launches_with_end", "launches_with_claim")
    per, totals = {}, {k: 0 for k in keys0}; totals["errors"] = []
    for repo in names:
        try:
            raw = gh_merged(repo, since[:10], fields="number,mergedAt", run=run)
            if len(raw) >= LIMIT: raise RuntimeError(f"truncated at {LIMIT} merges")
            gh = [p for p in raw if since <= (p.get("mergedAt") or "") <= until]
        except (RuntimeError, ValueError) as exc:
            print(f"journal_coverage: skip {repo}: {exc}", file=sys.stderr); totals["errors"].append(f"{repo}: {exc}")
            repo_l = [r for r in launches if r.get("repo") == repo]; with_end = with_claim = 0
            for r in repo_l:
                ks = ([("th", r["thread"])] if r.get("thread") else []) + ([("item", str(r["item"]))] if r.get("item") is not None else [])
                with_end += any(k in ends for k in ks); with_claim += (("item", str(r["item"])) in claims) if r.get("item") is not None else 0
            entry = {"github_merges": None, "error": str(exc), "merged_rows": 0, "any_merge_rows": 0, "launches": len(repo_l), "launches_with_end": with_end, "launches_with_claim": with_claim}
            per[repo] = entry
            for k in ("launches", "launches_with_end", "launches_with_claim"): totals[k] += entry[k]
            continue
        gkeys = {(repo, int(p["number"])) for p in gh if p.get("number") is not None}
        repo_l = [r for r in launches if r.get("repo") == repo]; with_end = with_claim = 0
        for r in repo_l:
            ks = ([("th", r["thread"])] if r.get("thread") else []) + ([("item", str(r["item"]))] if r.get("item") is not None else [])
            with_end += any(k in ends for k in ks); with_claim += (("item", str(r["item"])) in claims) if r.get("item") is not None else 0
        entry = {"github_merges": len(gkeys), "merged_rows": len(gkeys & exact), "any_merge_rows": len(gkeys & any_m), "launches": len(repo_l), "launches_with_end": with_end, "launches_with_claim": with_claim}
        per[repo] = entry
        for k in keys0: totals[k] += entry[k]
    return {"days": days, "since": since, "repos": per, "total": totals}
def format_text(report):
    lines = [f"journal coverage last {report['days']:g}d (since {report['since']} UTC)"]
    for repo, e in report["repos"].items():
        if e.get("github_merges") is None: lines.append(f"{repo}: ERROR {e.get('error')}"); continue
        g, m = e["github_merges"], e["merged_rows"]; pct = f"{(100 * m / g):.0f}%" if g else "n/a"
        lines.append(f"{repo}: github={g} merged_row={m} ({pct}) any_merge_row={e['any_merge_rows']} launches={e['launches']} with_end={e['launches_with_end']} with_claim={e['launches_with_claim']}")
    t = report["total"]; g, m = t["github_merges"], t["merged_rows"]; pct = f"{(100 * m / g):.0f}%" if g else "n/a"
    lines.append(f"TOTAL: github={g} merged_row={m} ({pct}) any_merge_row={t['any_merge_rows']} launches={t['launches']} with_end={t['launches_with_end']} with_claim={t['launches_with_claim']}")
    return "\n".join(lines)
def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__); p.add_argument("--days", type=float, default=3.0); p.add_argument("--json", action="store_true", dest="as_json")
    a = p.parse_args(argv)
    if not (isinstance(a.days, (int, float)) and a.days > 0): print("journal_coverage: --days must be > 0", file=sys.stderr); return 2
    report = summarize(days=a.days); print(json.dumps(report, sort_keys=True) if a.as_json else format_text(report)); return 0
if __name__ == "__main__": sys.exit(main())
