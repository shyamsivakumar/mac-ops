#!/usr/bin/env python3
"""Post-merge fault-rate verification and optional ticket reopen (VERIFY-1)."""
import argparse, json, os, re, sys
from pathlib import Path

_HERE = os.path.dirname(os.path.realpath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)
if __package__:
    from . import core_policy, gh_gateway, journal
else:
    import core_policy, gh_gateway, journal

FIXED, NOT_FIXED, TOO_EARLY = core_policy.FIXED, core_policy.NOT_FIXED, core_policy.TOO_EARLY
REPO_RE, EVENT_RE, SIG_RE = core_policy.REPO_RE, core_policy.EVENT_RE, core_policy.SIG_RE
parse_ts, parse_ticket = core_policy.parse_ts, core_policy.parse_ticket
parse_signature, extract_signature = core_policy.parse_signature, core_policy.extract_signature
_lookup, matches = core_policy._lookup, core_policy.matches
format_reopen_comment = core_policy.format_reopen_comment

def read_sources(sources=None):
    return core_policy.read_sources(list(sources) if sources else [journal.journal_dir()])

def verify_fix(event, fields, merged_at, sources=None, now=None, window_hours=72.0, min_window_hours=12.0, max_ratio=0.25, loaded=None):
    src = None if loaded is not None else (list(sources) if sources else [journal.journal_dir()])
    return core_policy.verify_fix(event, fields, merged_at, sources=src, now=now, window_hours=window_hours, min_window_hours=min_window_hours, max_ratio=max_ratio, loaded=loaded)

def _gh(cmd, repo, ticket, runner=None):
    if not REPO_RE.match(repo or "") or parse_ticket(ticket) is None:
        raise ValueError(f"invalid repo/ticket: {repo!r} #{ticket!r}")
    proc = (runner or gh_gateway.run)(cmd, timeout=60, caller_name="verify_fix")
    if proc.returncode != 0:
        raise RuntimeError((proc.stderr or proc.stdout or f"gh exited {proc.returncode}").strip())
    return proc.stdout

def reopen_ticket(repo, ticket, res, runner=None):
    comment = core_policy.format_reopen_comment(res)
    _gh(["gh", "issue", "reopen", str(ticket), "-R", repo, "--comment", comment], repo, ticket, runner)
    return comment

def main(argv=None, runner=None):
    ap = argparse.ArgumentParser(description="Verify whether a merged fix stopped its fault.")
    for name, kw in (("--repo", {"default": "shyamsivakumar/mac-ops"}), ("--ticket", {"type": int}), ("--merged-at", {}), ("--signature", {}), ("--event", {}), ("--field", {"action": "append", "default": []}), ("--source", {"action": "append"}), ("--window-hours", {"type": float, "default": 72.0}), ("--min-window-hours", {"type": float, "default": 12.0}), ("--max-ratio", {"type": float, "default": 0.25}), ("--now", {}), ("--reopen", {"action": "store_true"}), ("--batch", {}), ("--json", {"action": "store_true", "dest": "as_json"})):
        ap.add_argument(name, **kw)
    args = ap.parse_args(argv)
    try:
        cache, out = {}, []
        items = json.loads(sys.stdin.read() if args.batch == "-" else Path(args.batch).read_text(encoding="utf-8")) if args.batch else [{"repo": args.repo, "ticket": args.ticket, "signature": args.signature or (" ".join([args.event, *args.field]) if args.event else None), "merged_at": args.merged_at}]
        if not isinstance(items, list) or any(not isinstance(it, dict) for it in items):
            raise ValueError("invalid --batch input")
        for it in items:
            repo, ticket, merged_at = it.get("repo") or args.repo, parse_ticket(it.get("ticket")), it.get("merged_at")
            if not REPO_RE.match(repo or "") or (args.reopen and ticket is None):
                raise ValueError(f"invalid repo/ticket: {repo!r} #{ticket!r}")
            sig = it.get("signature") or (" ".join([it["event"], *(it.get("fields") or [])]) if it.get("event") else None)
            ev, flds = parse_signature(sig) if sig else extract_signature(json.loads(_gh(["gh", "issue", "view", str(ticket), "-R", repo, "--json", "body"], repo, ticket, runner)).get("body", ""))
            if merged_at is None:
                prs = json.loads(_gh(["gh", "pr", "list", "-R", repo, "--state", "merged", "--search", f"Refs #{ticket}", "--json", "number,mergedAt,body"], repo, ticket, runner))
                merged_at = max((p["mergedAt"] for p in prs if p.get("mergedAt") and re.search(rf"(?i)\b(?:refs|fixes|closes|resolves)\s+#{ticket}\b", p.get("body") or "")), default=None)
                if not merged_at:
                    raise ValueError(f"no merged PR found for #{ticket}; pass --merged-at")
            srcs = tuple(it.get("sources") or args.source or ())
            loaded = cache[srcs] if srcs in cache else cache.setdefault(srcs, read_sources(srcs or None))
            r = verify_fix(ev, flds, merged_at, now=it.get("now", args.now), window_hours=it.get("window_hours", args.window_hours), min_window_hours=it.get("min_window_hours", args.min_window_hours), max_ratio=it.get("max_ratio", args.max_ratio), loaded=loaded)
            r.update({"reopened": False, **({"repo": repo, "ticket": ticket} if ticket is not None else {})})
            out.append((repo, ticket, r))
        for repo, ticket, r in out:
            if args.reopen and r["verdict"] == NOT_FIXED:
                r["reopen_comment"], r["reopened"] = reopen_ticket(repo, ticket, r, runner), True
        print(json.dumps([r for _, _, r in out] if args.batch else out[0][2], indent=2) if args.as_json else "\n".join(f"{('#' + str(r['ticket']) + ' ') if 'ticket' in r else ''}{r['verdict']} before={r['before_count']}({r['before_rate']}/d) after={r['after_count']}({r['after_rate']}/d) after_h={r['after_hours']}h bad_lines={r['bad_lines']}" for _, _, r in out))
        return 0
    except (ValueError, OSError, RuntimeError) as exc:
        print(f"verify_fix: {exc}", file=sys.stderr)
        return 1
if __name__ == "__main__": raise SystemExit(main())
