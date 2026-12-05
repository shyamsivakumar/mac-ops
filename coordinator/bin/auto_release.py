#!/usr/bin/env python3
"""Auto-release pipeline for shyamsivakumar/alpha-agent merges to main."""
import argparse, json, math, os, re, subprocess, sys, time, urllib.error, urllib.request
from datetime import datetime, timezone
from pathlib import Path
_BIN = str(Path(__file__).resolve().parent)
if _BIN not in sys.path: sys.path.insert(0, _BIN)
import journal, tickets_config
REPO, PROJECT, SERVICE = "shyamsivakumar/alpha-agent", "b00a19ea", "d609e19a"
CANARY_CHANNEL, OWNER_ID, REPORT_ISSUE, BATCH_WINDOW, WATCH_SECONDS = "#botalerts_test", "710164108754026670", 313, 600, 600
SHA_RE = re.compile(r"^[0-9a-f]{40}$")
GATES = (
    ("sim", ("node", "sim/run.cjs", "--seconds", "60", "--max-seed", "100")),
    ("replay", ("node", "replay/run.cjs", "--full")),
    ("golden", ("node", "evidence/golden-path/run.cjs")),
    ("staging", ("heavy", "bash", "staging/replay.sh", "{head}")),
)
def enabled():
    if os.environ.get("AUTO_RELEASE", "").strip().lower() in ("0", "off", "false"): return False
    try: return tickets_config.load().get("autoRelease") not in (False, "off")
    except (OSError, ValueError): return True
def _sha(v):
    if not isinstance(v, str) or not SHA_RE.fullmatch(v): raise ValueError(f"invalid sha: {v!r}")
    return v
def _ts(v):
    if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v): return float(v)
    if isinstance(v, str) and v.strip():
        dt = datetime.fromisoformat(v.strip().replace("Z", "+00:00"))
        return (dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt).timestamp()
    raise ValueError(f"invalid timestamp: {v!r}")
def _check_cmd(argv):
    cmd = list(argv) if isinstance(argv, (list, tuple)) else []
    if not cmd or not all(isinstance(a, str) and a for a in cmd): raise ValueError("invalid command argv")
    if cmd[0] == "railway" and (len(cmd) != 9 or cmd[:3] != ["railway", "redeploy", "--commit"]
                                or cmd[4:] != ["--project", PROJECT, "--service", SERVICE, "--yes"]
                                or not SHA_RE.fullmatch(cmd[3])):
        raise ValueError(f"forbidden railway command: {cmd!r}")
    return cmd
def _rw_cmd(sha):
    return _check_cmd(["railway", "redeploy", "--commit", _sha(sha), "--project", PROJECT, "--service", SERVICE, "--yes"])
def plan(merges, window=BATCH_WINDOW):
    if isinstance(merges, (str, bytes, dict)) or isinstance(window, bool) or not isinstance(window, (int, float)) or not math.isfinite(window) or window < 0:
        raise ValueError("invalid merges or window")
    items, batches = [], []
    for i, raw in enumerate(merges):
        if not isinstance(raw, dict): raise ValueError("merge entry must be a dict")
        if raw.get("repo", REPO) != REPO or raw.get("branch", "main") != "main": continue
        pr = raw.get("pr")
        if pr is not None and (isinstance(pr, bool) or not isinstance(pr, int) or pr <= 0): raise ValueError(f"invalid pr: {pr!r}")
        ts = _ts(raw.get("merged_at"))
        e = {"repo": REPO, "branch": "main", "head": _sha(raw.get("head")), "merged_at": ts,
             **({"pr": pr} if pr is not None else {}), **({"miss_at": _ts(raw["miss_at"])} if raw.get("miss_at") is not None else {})}
        items.append((ts, pr or 0, i, e))
    for _, _, _, e in sorted(items, key=lambda r: r[:3]):
        if not batches or e["merged_at"] - batches[-1]["started_at"] > window:
            batches.append({"repo": REPO, "head": e["head"], "merges": [e], "started_at": e["merged_at"], "ended_at": e["merged_at"]})
        else:
            batches[-1]["merges"].append(e)
            batches[-1]["head"], batches[-1]["ended_at"] = e["head"], e["merged_at"]
    for b in batches:
        misses = [max(0.0, b["ended_at"] - m["miss_at"]) for m in b["merges"] if "miss_at" in m]
        b["prs"], b["miss_to_fix_s"] = [m["pr"] for m in b["merges"] if "pr" in m], (round(max(misses), 3) if misses else None)
    return batches
def daily_metric(runs):
    vals = sorted(r["miss_to_fix_s"] / 60.0 for r in runs if isinstance(r, dict) and r.get("status") == "passed"
                  and isinstance(r.get("miss_to_fix_s"), (int, float)) and r["miss_to_fix_s"] >= 0)
    if not vals: return {"count": 0, "median_m": None, "mean_m": None, "max_m": None}
    m = len(vals) // 2
    return {"count": len(vals), "median_m": round(vals[m] if len(vals) % 2 else (vals[m - 1] + vals[m]) / 2.0, 1),
            "mean_m": round(sum(vals) / len(vals), 1), "max_m": round(vals[-1], 1)}
def _fmt(res):
    mtf = f"{res['miss_to_fix_s'] / 60.0:.1f}m" if isinstance(res.get("miss_to_fix_s"), (int, float)) else "-"
    rb = "ok" if res.get("rolled_back") else ("failed" if res.get("status") == "rollback_failed" else "none")
    return res.get("prs") or (), mtf, rb
def format_dm(res):
    prs, mtf, rb = _fmt(res)
    return " ".join(f"alpha-agent auto-release {str(res['status']).upper()} head={res['head'][:8]} prs={','.join(f'#{p}' for p in prs) or '-'} failed={res.get('failed_stage') or 'none'} rollback={rb} miss_to_fix={mtf}".splitlines())
def format_issue_table(res):
    prs, mtf, rb = _fmt(res)
    return f"| Head | PRs | Status | Failed stage | Rollback | Miss-to-fix |\n| --- | --- | --- | --- | --- | --- |\n| `{res['head'][:8]}` | {', '.join(f'#{p}' for p in prs) or '-'} | {res['status']} | {res.get('failed_stage') or '-'} | {rb} | {mtf} |"
def _send_dm(line, api_base="https://discord.com/api/v10"):
    token = os.environ.get("DISCORD_BOT_TOKEN", "").strip()
    if not token: return False, "discord_token_missing"
    hdrs = {"Authorization": f"Bot {token}", "Content-Type": "application/json"}
    try:
        with urllib.request.urlopen(urllib.request.Request(f"{api_base}/users/@me/channels", json.dumps({"recipient_id": OWNER_ID}).encode(), hdrs, method="POST"), timeout=15) as r:
            cid = json.loads(r.read().decode() or "{}").get("id")
        if not isinstance(cid, str) or not cid.isdigit(): return False, "discord_invalid_dm_channel"
        with urllib.request.urlopen(urllib.request.Request(f"{api_base}/channels/{cid}/messages", json.dumps({"content": line[:2000], "allowed_mentions": {"parse": []}}).encode(), hdrs, method="POST"), timeout=15):
            return True, None
    except (urllib.error.URLError, OSError, ValueError) as exc: return False, exc.__class__.__name__
def _exec(stage, argv, *, dry_run=False, repo_dir=None, runner=None, timeout=900):
    cmd = _check_cmd(argv)
    if runner is not None:
        out = runner(stage, cmd)
        return cmd, (out if isinstance(out, bool) else (out[0] == 0 if isinstance(out, tuple) else getattr(out, "returncode", 1) == 0))
    if dry_run: return cmd, True
    try: return cmd, subprocess.run(cmd, cwd=repo_dir, env={**os.environ, "LIVE_TRADING": "0", "ALPACA_PAPER": "1"}, capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL).returncode == 0
    except (OSError, subprocess.SubprocessError): return cmd, False
def _finish(res, dry_run, runner, dm_sender, report=True):
    res["dm_line"], res["issue_table"] = format_dm(res), format_issue_table(res)
    if dry_run:
        if report: print(res["dm_line"] + "\n" + res["issue_table"])
        return res
    if report:
        ok, err = dm_sender(res["dm_line"]) if dm_sender else _send_dm(res["dm_line"])
        if not ok: res["dm_error"] = err or "dm_failed"
        if not _exec("report_issue", ["gh", "issue", "comment", str(REPORT_ISSUE), "-R", REPO, "--body", res["issue_table"]], runner=runner, timeout=60)[1]: res["issue_error"] = "issue_comment_failed"
    journal.emit("auto_release", "auto_release", repo=REPO, head=res["head"], status=res["status"], failed_stage=res["failed_stage"], rolled_back=res["rolled_back"], prs=res["prs"], miss_to_fix_s=res["miss_to_fix_s"])
    return res
def run(batch, *, previous_sha=None, dry_run=False, repo_dir=None, watch_seconds=WATCH_SECONDS, runner=None, dm_sender=None, head_check=None, is_enabled=None):
    if not isinstance(batch, dict) or batch.get("repo", REPO) != REPO or isinstance(watch_seconds, bool) or not isinstance(watch_seconds, (int, float)) or not math.isfinite(watch_seconds) or watch_seconds < 0: raise ValueError("invalid batch or watch_seconds")
    head, prev, check_on = _sha(batch.get("head")), (_sha(previous_sha) if previous_sha is not None else ("0" * 40 if dry_run else None)), (is_enabled or enabled)
    res = {"repo": REPO, "head": head, "previous_sha": prev, "prs": list(batch.get("prs") or ()), "miss_to_fix_s": batch.get("miss_to_fix_s"), "status": "passed", "failed_stage": None, "rolled_back": False, "stages": [], "commands": [], "dry_run": bool(dry_run)}
    if not check_on(): res["status"], res["failed_stage"] = "skipped", "disabled"; return _finish(res, dry_run, runner, dm_sender, report=False)
    if not dry_run and (prev is None or prev == head): res["status"], res["failed_stage"] = "failed", "preflight"; return _finish(res, dry_run, runner, dm_sender)
    def step(stage, argv):
        cmd, ok = _exec(stage, argv, dry_run=dry_run, repo_dir=repo_dir, runner=runner)
        res["commands"].append((stage, cmd)); res["stages"].append((stage, "passed" if ok else "failed")); return ok
    for stage, tmpl in GATES:
        if not step(stage, [p.format(head=head) for p in tmpl]): res["status"], res["failed_stage"] = "gate_failed", stage; return _finish(res, dry_run, runner, dm_sender)
    still_on = check_on()
    if not still_on or (head_check is not None and head_check() != head): res["status"], res["failed_stage"] = ("aborted", "disabled") if not still_on else ("superseded", "superseded"); return _finish(res, dry_run, runner, dm_sender)
    for stage, cmd in (("deploy", _rw_cmd(head)), ("canary", ["node", "bot1/canary.cjs", "--post-release", "--sha", head, "--channel", CANARY_CHANNEL]), ("watch", ["node", "scripts/check-system-health.mjs", "--sha", head, "--watch-seconds", str(int(watch_seconds))])):
        if not step(stage, cmd): res["failed_stage"], res["rolled_back"] = stage, step("rollback", _rw_cmd(prev)); res["status"] = "rolled_back" if res["rolled_back"] else "rollback_failed"; return _finish(res, dry_run, runner, dm_sender)
    return _finish(res, dry_run, runner, dm_sender)
def after_merge(repo, number, head, issue=None, merged_at=None, dry_run=False, now=None, flush=False, **kw):
    if repo != REPO or dry_run or not enabled(): return None
    ts, cur_now, seen, merges, last_ok = (time.time() if merged_at is None else _ts(merged_at)), (time.time() if now is None else _ts(now)), set(), [], None
    for row in journal.recent_rows(cur_now):
        if not isinstance(row, dict) or row.get("repo") != REPO or not isinstance(row.get("head"), str) or not SHA_RE.fullmatch(row["head"]): continue
        data = row.get("data") if isinstance(row.get("data"), dict) else {}
        if row.get("event") == "auto_release": seen.add(row["head"]); last_ok = row["head"] if data.get("status") == "passed" else last_ok
        elif row.get("event") == "merged" and data.get("landed_base", data.get("base", "main")) == "main": merges.append({"repo": REPO, "branch": "main", "head": row["head"], "pr": row.get("pr"), "merged_at": data.get("merged_at") or row.get("ts") or ts})
    if not any(m["head"] == head and m.get("pr") == number for m in merges): merges.append({"repo": REPO, "branch": "main", "head": _sha(head), "pr": number, "merged_at": ts})
    batches = plan(merges)
    return None if (not batches or batches[-1]["head"] in seen) else ({"status": "queued", "batch": batches[-1]} if (not flush and cur_now - batches[-1]["started_at"] < BATCH_WINDOW) else run(batches[-1], previous_sha=kw.pop("previous_sha", last_ok), dry_run=dry_run, **kw))
def main(argv=None):
    p = argparse.ArgumentParser(prog="auto_release"); p.add_argument("--merges", required=True); p.add_argument("--dry-run", action="store_true"); p.add_argument("--previous-sha"); p.add_argument("--watch-seconds", type=int, default=WATCH_SECONDS); a = p.parse_args(argv)
    try:
        batches = plan(json.loads(Path(a.merges).read_text(encoding="utf-8")))
        if not batches: raise ValueError("no eligible alpha-agent main merges")
        return 0 if all(run(b, previous_sha=a.previous_sha, dry_run=a.dry_run, watch_seconds=a.watch_seconds)["status"] == "passed" for b in batches) else 1
    except (OSError, ValueError) as exc: print(f"auto_release: {exc}", file=sys.stderr); return 1
if __name__ == "__main__": sys.exit(main())
