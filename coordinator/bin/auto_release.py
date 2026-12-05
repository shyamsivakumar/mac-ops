#!/usr/bin/env python3
import argparse, fcntl, json, math, os, re, subprocess, sys, tempfile, time, urllib.error, urllib.request
from datetime import datetime, timezone; from pathlib import Path; sys.path[:0] = [str(Path(__file__).resolve().parent)]; import journal, tickets_config
REPO, PROJECT, SERVICE, ENV_ID = "shyamsivakumar/alpha-agent", "b00a19ea-e989-4c5b-a385-fa3e6daf0b95", "d609e19a-70bb-4ce9-8d0e-a0fe876d16ab", "cbdf2e73-bb69-460e-aac6-554f67c02657"
CANARY_CHANNEL, OWNER_ID, REPORT_ISSUE, BATCH_WINDOW, WATCH_SECONDS, DEFAULT_REPO_DIR = "#botalerts_test", "710164108754026670", 313, 600, 600, str(Path.home() / "Code/alpha-trader")
SHA_RE, SHORT_SHA_RE, GATES = re.compile(r"^[0-9a-f]{40}$"), re.compile(r"^[0-9a-f]{8,40}$"), (("sim", ("node", "sim/run.cjs", "--seconds", "60", "--max-seed", "100")), ("replay", ("node", "replay/run.cjs", "--full")), ("golden", ("node", "evidence/golden-path/run.cjs")), ("staging", ("heavy", "bash", "staging/replay.sh", "{head}")))
def enabled():
    if os.environ.get("AUTO_RELEASE", "").strip().lower() in ("0", "off", "false"): return False
    try: return tickets_config.load().get("autoRelease") not in (False, "off")
    except (OSError, ValueError) as exc: journal.emit("auto_release_config_error", "auto_release", repo=REPO, error=str(exc)); return False
def _sha(v):
    if isinstance(v, str) and SHA_RE.fullmatch(v): return v
    raise ValueError(f"invalid sha: {v!r}")
def _ts(v):
    if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v): return float(v)
    if isinstance(v, str) and v.strip(): dt = datetime.fromisoformat(v.strip().replace("Z", "+00:00")); return (dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt).timestamp()
    raise ValueError(f"invalid timestamp: {v!r}")
def _check_cmd(argv):
    cmd = list(argv) if isinstance(argv, (list, tuple)) else []
    if not cmd or not all(isinstance(a, str) and a for a in cmd): raise ValueError("invalid command argv")
    if cmd[0] == "railway" and (len(cmd) != 11 or cmd[:3] != ["railway", "redeploy", "--commit"] or cmd[4:] != ["--project", PROJECT, "--environment", ENV_ID, "--service", SERVICE, "--yes"] or not SHA_RE.fullmatch(cmd[3])): raise ValueError(f"forbidden railway command: {cmd!r}")
    return cmd
def _rw_cmd(sha): return _check_cmd(["railway", "redeploy", "--commit", _sha(sha), "--project", PROJECT, "--environment", ENV_ID, "--service", SERVICE, "--yes"])
def plan(merges, window=BATCH_WINDOW):
    if isinstance(merges, (str, bytes, dict)) or isinstance(window, bool) or not isinstance(window, (int, float)) or not math.isfinite(window) or window < 0: raise ValueError("invalid merges or window")
    items, batches = [], []
    for i, raw in enumerate(merges):
        if not isinstance(raw, dict): raise ValueError("merge entry must be a dict")
        if raw.get("repo", REPO) != REPO or raw.get("branch", "main") != "main": continue
        pr, ts = raw.get("pr"), _ts(raw.get("merged_at"))
        if pr is not None and (isinstance(pr, bool) or not isinstance(pr, int) or pr <= 0): raise ValueError(f"invalid pr: {pr!r}")
        items.append((ts, pr or 0, i, {"repo": REPO, "branch": "main", "head": _sha(raw.get("head")), "merged_at": ts, **({"pr": pr} if pr is not None else {}), **({"miss_at": _ts(raw["miss_at"])} if raw.get("miss_at") is not None else {})}))
    for _, _, _, e in sorted(items, key=lambda r: r[:3]):
        if not batches or e["merged_at"] - batches[-1]["started_at"] > window: batches.append({"repo": REPO, "head": e["head"], "merges": [e], "started_at": e["merged_at"], "ended_at": e["merged_at"]})
        else: batches[-1]["merges"].append(e); batches[-1]["head"], batches[-1]["ended_at"] = e["head"], e["merged_at"]
    for b in batches: misses = [m["miss_at"] for m in b["merges"] if "miss_at" in m]; b["prs"], b["miss_at"] = [m["pr"] for m in b["merges"] if "pr" in m], (min(misses) if misses else None); b["miss_to_fix_s"] = round(max(0.0, b["ended_at"] - b["miss_at"]), 3) if b["miss_at"] is not None else None
    return batches
def daily_metric(runs, day=None):
    vals = sorted(r["miss_to_fix_s"] / 60.0 for r in runs if isinstance(r, dict) and r.get("status") == "passed" and isinstance(r.get("miss_to_fix_s"), (int, float)) and r["miss_to_fix_s"] >= 0 and (day is None or (isinstance(r.get("released_at"), (int, float)) and time.strftime("%Y-%m-%d", time.gmtime(r["released_at"])) == day)))
    if not vals: return {"count": 0, "median_m": None, "mean_m": None, "max_m": None}
    m = len(vals) // 2; return {"count": len(vals), "median_m": round(vals[m] if len(vals) % 2 else (vals[m - 1] + vals[m]) / 2.0, 1), "mean_m": round(sum(vals) / len(vals), 1), "max_m": round(vals[-1], 1)}
def _fmt(res): return (res.get("prs") or (), f"{res['miss_to_fix_s'] / 60.0:.1f}m" if isinstance(res.get("miss_to_fix_s"), (int, float)) else "-", "ok" if res.get("rolled_back") else ("failed" if res.get("status") == "rollback_failed" else "none"))
def format_dm(res): prs, mtf, rb = _fmt(res); return " ".join(f"alpha-agent auto-release {str(res['status']).upper()} head={res['head'][:8]} prs={','.join(f'#{p}' for p in prs) or '-'} failed={res.get('failed_stage') or 'none'} rollback={rb} miss_to_fix={mtf}".splitlines())
def format_issue_table(res): prs, mtf, rb = _fmt(res); return f"| Head | PRs | Status | Failed stage | Rollback | Miss-to-fix |\n| --- | --- | --- | --- | --- | --- |\n| `{res['head'][:8]}` | {', '.join(f'#{p}' for p in prs) or '-'} | {res['status']} | {res.get('failed_stage') or '-'} | {rb} | {mtf} |"
def _http_json(url, body=None, hdrs=None):
    with urllib.request.urlopen(urllib.request.Request(url, json.dumps(body).encode() if body is not None else None, hdrs or {}, method="POST" if body is not None else "GET"), timeout=15) as r: return json.loads(r.read().decode() or "{}")
def _send_dm(line, api_base="https://discord.com/api/v10"):
    token = os.environ.get("DISCORD_BOT_TOKEN", "").strip()
    if not token: return False, "discord_token_missing"
    try:
        hdrs = {"Authorization": f"Bot {token}", "Content-Type": "application/json"}; dm = _http_json(f"{api_base}/users/@me/channels", {"recipient_id": OWNER_ID}, hdrs); cid = dm.get("id") if isinstance(dm, dict) else None
        if not isinstance(cid, str) or not cid.isdigit(): return False, "discord_invalid_dm_channel"
        sent = _http_json(f"{api_base}/channels/{cid}/messages", {"content": line[:2000], "allowed_mentions": {"parse": []}}, hdrs); return (True, None) if (isinstance(sent, dict) and isinstance(sent.get("id"), str) and sent["id"].isdigit()) else (False, "discord_invalid_message")
    except (urllib.error.URLError, OSError, ValueError) as exc: return False, exc.__class__.__name__
def _read_health(url):
    try: h, lv = _http_json(f"{url.rstrip('/')}/health"), _http_json(f"{url.rstrip('/')}/live"); return (h, lv) if isinstance(h, dict) and isinstance(lv, dict) else (None, None)
    except (urllib.error.URLError, OSError, ValueError): return None, None
def _watch(head, secs, health_url, health_reader=None, sleep=time.sleep):
    read, end = (health_reader or ((lambda: _read_health(health_url)) if health_url else None)), time.monotonic() + secs
    while read is not None:
        h, lv = read(); got = str(h.get("sourceSha") or "") if isinstance(h, dict) else ""
        if not isinstance(lv, dict) or lv.get("live") is not False or not (got == head or (len(got) >= 8 and head.startswith(got))): return False
        if end - time.monotonic() <= 0: return True
        sleep(min(30.0, max(0.0, end - time.monotonic())))
    return False
def _exec(stage, argv, *, dry_run=False, cwd=None, runner=None, timeout=900):
    cmd = _check_cmd(argv)
    if runner is not None: out = runner(stage, cmd); return cmd, (out if isinstance(out, bool) else (out[0] == 0 if isinstance(out, tuple) else getattr(out, "returncode", 1) == 0))
    if dry_run: return cmd, True
    try: return cmd, subprocess.run(cmd, cwd=cwd, env={**os.environ, "LIVE_TRADING": "0", "ALPACA_PAPER": "1"}, capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL).returncode == 0
    except (OSError, subprocess.SubprocessError): return cmd, False
def _unrecovered(jrows):
    open_heads, reported = set(), set()
    for r in jrows:
        ev, d = r.get("event"), (r.get("data") if isinstance(r.get("data"), dict) else r)
        if ev == "auto_release_started": open_heads.add(r["head"]); reported.clear()
        elif ev == "auto_release" and d.get("status") in ("passed", "rolled_back"): open_heads.discard(r["head"])
        elif ev == "auto_release_blocked": reported.add(r["head"])
    return open_heads, reported
def _finish(res, dry_run, runner, dm_sender, report=True, now_fn=time.time, event="auto_release"):
    if res["status"] == "passed": res["released_at"] = now_fn(); res["miss_to_fix_s"] = round(max(0.0, res["released_at"] - res["miss_at"]), 3) if isinstance(res.get("miss_at"), (int, float)) else res.get("miss_to_fix_s")
    res["dm_line"], res["issue_table"] = format_dm(res), format_issue_table(res)
    if dry_run: (report and print(res["dm_line"] + "\n" + res["issue_table"])); return res
    if report:
        ok, err = dm_sender(res["dm_line"]) if dm_sender else _send_dm(res["dm_line"]); (not ok and res.__setitem__("dm_error", err or "dm_failed"))
        if not _exec("report_issue", ["gh", "issue", "comment", str(REPORT_ISSUE), "-R", REPO, "--body", res["issue_table"]], runner=runner, timeout=60)[1]: res["issue_error"] = "issue_comment_failed"
    journal.emit(event, "auto_release", repo=REPO, head=res["head"], status=res["status"], failed_stage=res["failed_stage"], rolled_back=res["rolled_back"], prs=res["prs"], miss_to_fix_s=res["miss_to_fix_s"], released_at=res.get("released_at"), dm_error=res.get("dm_error"), issue_error=res.get("issue_error")); return res
def run(batch, *, previous_sha=None, dry_run=False, repo_dir=None, health_url=None, watch_seconds=WATCH_SECONDS, runner=None, dm_sender=None, head_check=None, is_enabled=None, health_reader=None, now_fn=time.time, sleep=time.sleep):
    if not isinstance(batch, dict) or batch.get("repo", REPO) != REPO or isinstance(watch_seconds, bool) or not isinstance(watch_seconds, (int, float)) or not math.isfinite(watch_seconds) or watch_seconds < 0: raise ValueError("invalid batch or watch_seconds")
    head, check_on, lock_fh, wt_dir, work_cwd, prev = _sha(batch.get("head")), (is_enabled or enabled), None, None, repo_dir, (_sha(previous_sha) if previous_sha is not None else ("0" * 40 if dry_run else None))
    h_url = health_url or (os.environ.get("AUTO_RELEASE_HEALTH_URL", "").strip() if runner is None else "") or None
    res = {"repo": REPO, "head": head, "previous_sha": prev, "prs": list(batch.get("prs") or ()), "miss_at": batch.get("miss_at"), "miss_to_fix_s": batch.get("miss_to_fix_s"), "status": "passed", "failed_stage": None, "rolled_back": False, "stages": [], "commands": [], "dry_run": bool(dry_run)}
    if not check_on(): res["status"], res["failed_stage"] = "skipped", "disabled"; return _finish(res, dry_run, runner, dm_sender, report=False, now_fn=now_fn, event="auto_release_skipped")
    if not dry_run:
        os.makedirs(journal.journal_dir(), exist_ok=True); lock_fh = open(os.path.join(journal.journal_dir(), ".auto-release.lock"), "w")
        try: fcntl.flock(lock_fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError: lock_fh.close(); res["status"], res["failed_stage"] = "busy", "lock"; return res
    try:
        jrows = [] if dry_run else [r for r in journal.recent_rows() if isinstance(r, dict) and r.get("repo") == REPO and isinstance(r.get("head"), str)]
        open_heads, reported = _unrecovered(jrows)
        if open_heads: res["status"], res["failed_stage"] = "failed", "blocked_unrecovered"; return _finish(res, dry_run, runner, dm_sender, report=head not in reported, now_fn=now_fn, event="auto_release_blocked")
        if not dry_run and (health_reader or h_url or runner is None):
            h, lv = (health_reader() if health_reader else (_read_health(h_url) if h_url else (None, None)))
            if not isinstance(h, dict) or not isinstance(lv, dict) or lv.get("live") is not False: res["status"], res["failed_stage"] = "failed", "preflight_live"; return _finish(res, dry_run, runner, dm_sender, now_fn=now_fn)
            serving = h.get("sourceSha") if isinstance(h.get("sourceSha"), str) else ""
            if SHA_RE.fullmatch(serving): prev = res["previous_sha"] = serving
            elif not (prev and SHORT_SHA_RE.fullmatch(serving) and prev.startswith(serving)): prev = res["previous_sha"] = None
        if not dry_run and (prev is None or prev == head): res["status"], res["failed_stage"] = "failed", "preflight"; return _finish(res, dry_run, runner, dm_sender, now_fn=now_fn)
        if not dry_run and runner is None:
            rdir, wt_dir = (repo_dir or DEFAULT_REPO_DIR), tempfile.mkdtemp(prefix="auto-release-"); ok_add = subprocess.run(["git", "-C", rdir, "worktree", "add", "--detach", wt_dir, head], capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL).returncode == 0; got = subprocess.run(["git", "-C", wt_dir, "rev-parse", "HEAD"], capture_output=True, text=True, timeout=30, stdin=subprocess.DEVNULL).stdout.strip() if ok_add else ""
            if not ok_add or got != head or not all((Path(wt_dir) / p).is_file() for p in ("staging/replay.sh", "bot1/canary.cjs")): res["status"], res["failed_stage"] = "failed", "preflight_checkout"; return _finish(res, dry_run, runner, dm_sender, now_fn=now_fn)
            work_cwd = wt_dir
        def step(stage, argv): cmd, ok = _exec(stage, argv, dry_run=dry_run, cwd=work_cwd, runner=runner); res["commands"].append((stage, cmd)); res["stages"].append((stage, "passed" if ok else "failed")); return ok
        for stage, tmpl in GATES:
            if not step(stage, [p.format(head=head) for p in tmpl]): res["status"], res["failed_stage"] = "gate_failed", stage; return _finish(res, dry_run, runner, dm_sender, now_fn=now_fn)
        still_on = check_on()
        if not still_on or (head_check is not None and head_check() != head): res["status"], res["failed_stage"] = ("aborted", "disabled") if not still_on else ("superseded", "superseded"); return _finish(res, dry_run, runner, dm_sender, now_fn=now_fn)
        if not dry_run: journal.emit("auto_release_started", "auto_release", repo=REPO, head=head, previous_sha=prev, phase="deploy")
        def rollback(failed):
            res["failed_stage"], ok_rb = failed, step("rollback", _rw_cmd(prev))
            if ok_rb and not dry_run and (health_reader or h_url): ok_rb = _watch(prev, 0, h_url, health_reader=health_reader, sleep=sleep)
            res["rolled_back"], res["status"] = ok_rb, ("rolled_back" if ok_rb else "rollback_failed"); return _finish(res, dry_run, runner, dm_sender, now_fn=now_fn)
        for stage, cmd in (("deploy", _rw_cmd(head)), ("canary", ["node", "bot1/canary.cjs", "--post-release", "--sha", head, "--channel", CANARY_CHANNEL])):
            if not step(stage, cmd): return rollback(stage)
        watch_ok = step("watch", ["watch", head, str(int(watch_seconds))]) if (runner is not None or dry_run) else _watch(head, watch_seconds, h_url, health_reader=health_reader, sleep=sleep); (runner is None and not dry_run and res["stages"].append(("watch", "passed" if watch_ok else "failed")))
        return rollback("watch") if not watch_ok else _finish(res, dry_run, runner, dm_sender, now_fn=now_fn)
    finally:
        if wt_dir: subprocess.run(["git", "-C", repo_dir or DEFAULT_REPO_DIR, "worktree", "remove", "--force", wt_dir], capture_output=True, timeout=60, stdin=subprocess.DEVNULL)
        if lock_fh: lock_fh.close()
def after_merge(repo, number, head, issue=None, merged_at=None, miss_at=None, dry_run=False, now=None, flush=False, **kw):
    if repo != REPO or dry_run or not enabled(): return None
    ts, cur_now, seen, non_main, merges, last_ok, result, prev = (time.time() if merged_at is None else _ts(merged_at)), (time.time() if now is None else _ts(now)), set(), set(), [], None, None, kw.pop("previous_sha", None)
    for row in journal.recent_rows(cur_now):
        if not isinstance(row, dict) or row.get("repo") != REPO or not isinstance(row.get("head"), str) or not SHA_RE.fullmatch(row["head"]): continue
        data = row.get("data") if isinstance(row.get("data"), dict) else {}
        if row.get("event") == "auto_release": seen.add(row["head"]); last_ok = row["head"] if data.get("status") == "passed" else last_ok
        elif row.get("event") == "merged":
            if data.get("landed_base", data.get("base", "main")) == "main": merges.append({"repo": REPO, "branch": "main", "head": row["head"], "pr": row.get("pr"), "merged_at": data.get("merged_at") or row.get("ts") or ts, **({"miss_at": data["miss_at"]} if data.get("miss_at") is not None else {})})
            else: non_main.add((row.get("pr"), row["head"]))
    if (number, head) not in non_main and not any(m["head"] == head and m.get("pr") == number for m in merges): merges.append({"repo": REPO, "branch": "main", "head": _sha(head), "pr": number, "merged_at": ts, **({"miss_at": _ts(miss_at)} if miss_at is not None else {})})
    for batch in plan(merges):
        if batch["head"] in seen: continue
        if not flush and cur_now - batch["started_at"] < BATCH_WINDOW: return {"status": "queued", "batch": batch}
        result = run(batch, previous_sha=(prev or last_ok), dry_run=dry_run, **kw); seen.add(result["head"])
        if result["status"] != "passed": return result
        prev = last_ok = result["head"]
    return result
def main(argv=None):
    p = argparse.ArgumentParser(prog="auto_release"); [p.add_argument(f, **kw) for f, kw in (("--merges", {"required": True}), ("--dry-run", {"action": "store_true"}), ("--previous-sha", {}), ("--repo-dir", {}), ("--health-url", {}), ("--watch-seconds", {"type": int, "default": WATCH_SECONDS}))]; a = p.parse_args(argv)
    try:
        batches, prev = plan(json.loads(Path(a.merges).read_text(encoding="utf-8"))), a.previous_sha
        if not batches: raise ValueError("no eligible alpha-agent main merges")
        for b in batches:
            r = run(b, previous_sha=prev, dry_run=a.dry_run, repo_dir=a.repo_dir, health_url=a.health_url, watch_seconds=a.watch_seconds)
            if r["status"] != "passed" or r.get("dm_error") or r.get("issue_error"): return 1
            prev = r["head"]
        return 0
    except (OSError, ValueError) as exc: print(f"auto_release: {exc}", file=sys.stderr); return 1
if __name__ == "__main__": sys.exit(main())
