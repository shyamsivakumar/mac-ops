#!/usr/bin/env python3
import argparse, json, os, re, subprocess, sys, time
from pathlib import Path
from tempfile import TemporaryDirectory

import gh_gateway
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
emit_merged_once = lambda repo, number, head, ticket, fields, now=None: journal.emit("merged", "merge_watch", repo=repo, pr=number, head=head, ticket=ticket, **fields)
def run_watch(state_path=STATE, lookback_days=LOOKBACK, dry_run=False, now=None, run=subprocess.run, repos=None):
    now = time.time() if now is None else now
    floor = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now - lookback_days * 86400))
    try: state = json.load(open(state_path)); state = state if isinstance(state, dict) else {}
    except Exception as exc:
        (None if isinstance(exc, FileNotFoundError) else print(f"merge_watch: state unreadable: {exc}", file=sys.stderr)); state = {}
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
        truncated, written, newest, hold = len(merged) >= LIMIT, 0, cursor, False
        truncated and print(f"merge_watch: {repo}: truncated at {LIMIT}, cursor held", file=sys.stderr)
        for pr in merged:
            at, number, head = pr.get("mergedAt") or "", pr.get("number"), pr.get("headRefOid")
            if number is None or not head or (not cursor and at and at < floor): continue
            prior = by_pr.setdefault((repo, int(number)), [])
            if any(r.get("event") == "merged" for r in prior): newest = max(newest or "", at); continue
            found = REFS.search(pr.get("body") or "")
            data = (by_head.get((repo, head)) or {}).get("data"); data = data if isinstance(data, dict) else {}
            fields = {"path": classify_path(prior, pr.get("mergedBy"), repo_cfg), "merged_at": at or None, **({"verdict": data["verdict"]} if "verdict" in data else {})}
            ticket = int(found.group(1)) if found else None
            row = True if dry_run else emit_merged_once(repo, int(number), head, ticket, fields)
            if row is None and not dry_run and not any(isinstance(r, dict) and r.get("event") == "merged" and r.get("repo") == repo and r.get("pr") == int(number) for r in journal.recent_rows(now)):
                hold = True; continue
            written += 1; newest = max(newest or "", at); (not dry_run) and prior.append({"event": "merged", "actor": "merge_watch", "repo": repo, "pr": int(number)})
        if newest and not truncated and not hold: advanced[repo] = newest
        total += written; print(f"merge_watch: {repo}: wrote {written}, cursor {advanced.get(repo) or cursor or floor}")
    if not dry_run: os.makedirs(os.path.dirname(state_path) or ".", exist_ok=True); tmp = state_path + ".tmp"; open(tmp, "w").write(json.dumps(advanced, sort_keys=True, indent=2) + "\n"); os.replace(tmp, state_path)
    return total
def post_merge_watch(rows, merge):
    if not isinstance(merge, dict) or type(merge.get("ts")) not in (int, float):
        return []
    ticks = {r["ts"]: r for r in rows if isinstance(r, dict) and r.get("event") == "merge_health_tick"
             and type(r.get("ts")) in (int, float) and 0 <= r["ts"] < float("inf")}
    before = ticks.get(max((ts for ts in ticks if ts < merge["ts"]), default=None), {})
    if (not merge.get("sha") or not merge.get("parent") or before.get("head") != merge["parent"]
            or not isinstance(before.get("data"), dict)):
        return []
    after = [ticks[ts]["data"] for ts in sorted(ts for ts in ticks if ts >= merge["ts"])[:2]
             if ticks[ts].get("head") == merge["sha"] and isinstance(ticks[ts].get("data"), dict)]
    regressions = []
    required_ticks = {"selftest": 1, "journal_writes": 1, "gate_runs": 2, "builder_starts": 2, "load": 2}
    for signal, required in required_ticks.items():
        if before["data"].get(signal) is True and sum(tick.get(signal) is False for tick in after) >= required:
            regressions.append(dict(merge=merge["sha"], signal=signal, before=True, after=False))
    return regressions


def revert_merge(repo, sha, *, signal=None, before=None, after=None):
    if repo != "shyamsivakumar/mac-ops" or not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{40}", sha):
        return False
    branch = f"auto-revert-{sha}"
    ref = f"refs/heads/{branch}"

    def gh(*args):
        result = gh_gateway.run(["gh", *args], timeout=30, fresh=True, caller_name="merge_watch")
        if result.returncode:
            raise RuntimeError(f"gh {' '.join(args[:2])} exited {result.returncode}")
        return result.stdout.strip()

    def receive(number):
        fields = "number,state,baseRefName,baseRefOid,headRefName,headRefOid,isCrossRepository,mergeCommit"
        pr = json.loads(gh("pr", "view", str(number), "-R", repo, "--json", fields))
        if (pr["number"] != number or pr["baseRefName"] != "main" or pr["headRefName"] != branch
                or pr["isCrossRepository"] is not False or pr["state"] not in ("OPEN", "MERGED")):
            raise RuntimeError("revert pull request identity changed")
        return pr

    try:
        if any(row.get("event") == "auto_revert" and row.get("repo") == repo and row["data"].get("merge") == sha
               for row in journal.recent_rows() if isinstance(row, dict) and isinstance(row.get("data"), dict)):
            return True
        installer = Path(journal.installation_receipt()["checkout"]) / "install_coordinator.py"
        if not installer.is_absolute() or not installer.is_file():
            raise RuntimeError("canonical installer unavailable")
        pulls = json.loads(gh("api", f"repos/{repo}/commits/{sha}/pulls"))
        matches = [pr["number"] for pr in pulls if pr["merge_commit_sha"] == sha
                   and pr["merged_at"] and pr["base"]["ref"] == "main"]
        if len(matches) != 1 or type(matches[0]) is not int or matches[0] < 1:
            raise RuntimeError("no unique pull request merged at that SHA")
        existing = json.loads(gh("pr", "list", "-R", repo, "--state", "all", "--head", branch, "--json", "number"))
        if not isinstance(existing, list) or len(existing) > 1:
            raise RuntimeError("ambiguous revert pull request")
        number = existing[0]["number"] if existing else None
        if existing and (type(number) is not int or number < 1):
            raise RuntimeError("invalid revert pull request number")
        pr = receive(number) if number else None
        with TemporaryDirectory(prefix="mac-ops-revert-") as checkout:
            def git(*args):
                return subprocess.check_output(["git", *args], cwd=checkout, stderr=subprocess.PIPE,
                                               timeout=60).removesuffix(b"\n")

            def delta(old, new):
                return git("diff-tree", "--no-commit-id", "-r", "--raw", "--no-abbrev", "--no-renames", "-z", old, new)

            git("clone", "--quiet", "--no-tags", "--single-branch", "--branch", "main",
                f"https://github.com/{repo}.git", ".")
            base = git("rev-parse", "HEAD").decode("ascii")
            if sha.encode() not in git("rev-list", "--first-parent", base).splitlines():
                raise RuntimeError("target is outside main's first-parent history")
            inverse = delta(sha, f"{sha}^1")
            if not inverse:
                raise RuntimeError("target merge has no changes")
            if not pr or pr["state"] == "OPEN":
                pushed = bool(git("ls-remote", "--refs", "origin", ref))
                if pushed:
                    git("fetch", "--no-tags", "origin", ref)
                    head = git("rev-parse", "FETCH_HEAD").decode("ascii")
                elif pr:
                    raise RuntimeError("revert branch is missing")
                else:
                    parents = git("show", "-s", "--format=%P", sha).split()
                    git("revert", "--no-edit", *(["-m", "1"] if len(parents) > 1 else []), sha)
                    head = git("rev-parse", "HEAD").decode("ascii")
                if delta(base, git("merge-tree", "--write-tree", base, head).decode("ascii")) != inverse:
                    raise RuntimeError("revert would change more than the target merge")
                if not pushed:
                    git("-c", "remote.origin.mirror=false", "push", "--no-follow-tags", "--recurse-submodules=no",
                        "origin", f"{head}:{ref}")
                if not number:
                    url = gh("pr", "create", "-R", repo, "--base", "main", "--head", branch,
                             "--title", f"Revert #{matches[0]}", "--body", f"Reverts {sha}.")
                    match = re.fullmatch(rf"https://github\.com/{re.escape(repo)}/pull/([1-9][0-9]*)", url)
                    if not match:
                        raise RuntimeError("revert pull request URL unreadable")
                    number = int(match[1])
                pr = receive(number)
                if pr["headRefOid"] != head or (pr["state"] == "OPEN" and pr["baseRefOid"] != base):
                    raise RuntimeError("revert pull request head or base moved")
                if pr["state"] == "OPEN":
                    gh("pr", "merge", str(number), "-R", repo, "--squash", "--match-head-commit", head)
                    pr = receive(number)
            landed = (pr["mergeCommit"] or {}).get("oid", "")
            if pr["state"] != "MERGED" or not re.fullmatch(r"[0-9a-f]{40}", landed):
                raise RuntimeError("revert merge unconfirmed")
            git("fetch", "--no-tags", "origin", "refs/heads/main")
            if (landed.encode() not in git("rev-list", "--first-parent", "FETCH_HEAD").splitlines()
                    or delta(f"{landed}^1", landed) != inverse):
                raise RuntimeError("landed pull request is not the exact inverse on main")
        subprocess.run([sys.executable, "-I", str(installer), "install"], cwd=installer.parent,
                       capture_output=True, timeout=300, check=True)
        journal.installation_receipt.cache_clear()
        receipt = journal.emit("auto_revert", "merge_watch", repo=repo, pr=number, merge=sha,
                               signal=signal, before=before, after=after, revert=landed)
        if receipt is None or receipt.get("spooled"):
            raise RuntimeError("auto_revert journal write unconfirmed")
        return True
    except (OSError, subprocess.SubprocessError, RuntimeError, AttributeError, KeyError, TypeError, ValueError) as exc:
        reason = str(exc) if type(exc) is RuntimeError else type(exc).__name__
        print(f"merge_watch: revert {sha} incomplete: {reason}", file=sys.stderr)
        return False


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__); p.add_argument("--state", default=os.environ.get("COORD_MERGE_WATCH_STATE", STATE)); p.add_argument("--lookback-days", type=float, default=LOOKBACK); p.add_argument("--dry-run", action="store_true"); a = p.parse_args(argv)
    print(f"merge_watch: wrote {run_watch(state_path=a.state, lookback_days=a.lookback_days, dry_run=a.dry_run)} merged row(s)"); return 0
if __name__ == "__main__": sys.exit(main())
