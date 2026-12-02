#!/usr/bin/env python3
import argparse, fcntl, json, os, re, subprocess, sys, time
import journal
REFS = re.compile(r"\bRefs #(\d+)")
LANE_EV = frozenset(("gate_queued", "gate_verdict", "merge_held"))
STATE = os.path.expanduser("~/.local/state/coordinator/merge-watch-cursors.json")
TICKETS = os.path.join(os.path.dirname(os.path.realpath(__file__)), "..", "config", "tickets.json")
LOOKBACK, LIMIT = 3, 300
def watched_repos(path=TICKETS):
    try: repos = dict(json.load(open(path)).get("repos") or {})
    except (OSError, ValueError) as exc:
        print(f"merge_watch: tickets unreadable: {exc}", file=sys.stderr); repos = {}
    repos.setdefault("shyamsivakumar/sams-llm-wiki", {}); return repos
def gh_merged(repo, since_day, fields="number,headRefOid,body,mergedAt,mergedBy", run=subprocess.run):
    cmd = ["gh", "pr", "list", "-R", repo, "--state", "merged", "--search", f"merged:>={since_day}", "--limit", str(LIMIT), "--json", fields]
    try: r = run(cmd, capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired) as exc: raise RuntimeError(str(exc)) from exc
    if r.returncode: raise RuntimeError((r.stderr or r.stdout or "gh failed").strip())
    try: rows = json.loads(r.stdout or "[]")
    except ValueError as exc: raise RuntimeError(f"bad json: {exc}") from exc
    if not isinstance(rows, list): raise RuntimeError("gh pr list did not return a list")
    return rows
def classify_path(prior, merged_by, cfg):
    events, actors = {r.get("event") for r in prior}, {r.get("actor") for r in prior}
    if events & LANE_EV and "lane" in actors: return "lane"
    if (cfg or {}).get("builtBy") == "harness" or "harness" in actors: return "harness"
    if isinstance(merged_by, dict) and merged_by.get("login") and not merged_by.get("is_bot"): return "human"
    return "outside"
def emit_merged_once(repo, number, head, ticket, fields, now):
    path = journal.journal_path(now); os.makedirs(journal.journal_dir(), exist_ok=True); fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX); os.lseek(fd, 0, os.SEEK_SET)
        for line in os.read(fd, 1 << 28).splitlines():
            try: row = json.loads(line)
            except ValueError: continue
            if isinstance(row, dict) and row.get("event") == "merged" and row.get("repo") == repo and row.get("pr") == number: return None
        extra = dict(fields); row = {"v": journal.VERSION, "ts": time.time(), "event": "merged", "actor": "merge_watch"}
        vals = {"repo": repo, "ticket": ticket, "pr": number, "head": head}
        for key in journal.COMMON: row[key] = vals[key] if key in vals else extra.pop(key, None)
        row["data"] = {**extra, "sha": journal.installed_sha(), "manifest": (journal.installation_receipt().get("manifest") or {}).get(row.get("arm") or "control")}
        os.lseek(fd, 0, os.SEEK_END); os.write(fd, (json.dumps(row, default=str, separators=(",", ":")) + "\n").encode()); return row
    finally: os.close(fd)
def run_watch(state_path=STATE, lookback_days=LOOKBACK, dry_run=False, now=None, run=subprocess.run, repos=None):
    now = time.time() if now is None else now
    floor = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now - lookback_days * 86400))
    try: state = json.load(open(state_path)); state = state if isinstance(state, dict) else {}
    except Exception as exc:
        if not isinstance(exc, FileNotFoundError): print(f"merge_watch: state unreadable: {exc}", file=sys.stderr)
        state = {}
    cfg, by_pr, by_head, total, advanced = (repos if repos is not None else watched_repos()), {}, {}, 0, dict(state)
    for row in journal.recent_rows(now):
        if not isinstance(row, dict): continue
        repo, pr = row.get("repo"), row.get("pr")
        if isinstance(repo, str) and pr is not None: by_pr.setdefault((repo, int(pr) if str(pr).isdigit() else pr), []).append(row)
        if row.get("event") == "gate_verdict" and row.get("head"): by_head[(repo, row["head"])] = row
    for repo, repo_cfg in sorted(cfg.items()):
        cursor = state.get(repo)
        try: merged = gh_merged(repo, (cursor or floor)[:10], run=run)
        except RuntimeError as exc:
            print(f"merge_watch: skip {repo}: {exc}", file=sys.stderr); continue
        truncated, written, newest = len(merged) >= LIMIT, 0, cursor
        if truncated: print(f"merge_watch: {repo}: truncated at {LIMIT}, cursor held", file=sys.stderr)
        for pr in merged:
            at, number, head = pr.get("mergedAt") or "", pr.get("number"), pr.get("headRefOid")
            if number is None or not head or (not cursor and at and at < floor): continue
            prior = by_pr.setdefault((repo, int(number)), [])
            if any(r.get("event") == "merged" for r in prior): newest = max(newest or "", at); continue
            found = REFS.search(pr.get("body") or "")
            data = (by_head.get((repo, head)) or {}).get("data"); data = data if isinstance(data, dict) else {}
            fields = {"path": classify_path(prior, pr.get("mergedBy"), repo_cfg), "merged_at": at or None}
            if "verdict" in data: fields["verdict"] = data["verdict"]
            ticket = int(found.group(1)) if found else None
            wrote = True if dry_run else emit_merged_once(repo, int(number), head, ticket, fields, now) is not None
            if wrote and not dry_run: prior.append({"event": "merged", "actor": "merge_watch", "repo": repo, "pr": int(number)})
            written += int(wrote); newest = max(newest or "", at)
        if newest and not truncated: advanced[repo] = newest
        total += written; print(f"merge_watch: {repo}: wrote {written}, cursor {advanced.get(repo) or cursor or floor}")
    if not dry_run:
        os.makedirs(os.path.dirname(state_path) or ".", exist_ok=True); tmp = state_path + ".tmp"
        with open(tmp, "w") as fh: json.dump(advanced, fh, sort_keys=True, indent=2); fh.write("\n"); os.replace(tmp, state_path)
    return total
def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__); p.add_argument("--state", default=os.environ.get("COORD_MERGE_WATCH_STATE", STATE))
    p.add_argument("--lookback-days", type=float, default=LOOKBACK); p.add_argument("--dry-run", action="store_true"); a = p.parse_args(argv)
    print(f"merge_watch: wrote {run_watch(state_path=a.state, lookback_days=a.lookback_days, dry_run=a.dry_run)} merged row(s)"); return 0
if __name__ == "__main__": sys.exit(main())
