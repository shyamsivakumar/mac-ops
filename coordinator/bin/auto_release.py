#!/usr/bin/env python3
import argparse, fcntl, json, math, os, re, subprocess, sys, tempfile, time, urllib.error, urllib.request
from pathlib import Path; from typing import TYPE_CHECKING; sys.path[:0] = [str(Path(__file__).resolve().parent)]; import journal, tickets_config
if TYPE_CHECKING:
    import core_gh
elif __package__:
    from . import core_gh
else:
    import core_gh
REPO, PROJECT, SERVICE, ENV_ID = core_gh.AUTO_RELEASE_REPO, core_gh.AUTO_RELEASE_PROJECT, core_gh.AUTO_RELEASE_SERVICE, core_gh.AUTO_RELEASE_ENV_ID
CANARY_CHANNEL, OWNER_ID, REPORT_ISSUE, BATCH_WINDOW, WATCH_SECONDS, DEFAULT_REPO_DIR = "#botalerts_test", "710164108754026670", 313, core_gh.AUTO_RELEASE_BATCH_WINDOW, 600, str(Path.home() / "Code/alpha-trader")
SHA_RE, SHORT_SHA_RE, TERMINAL_STATUSES, MAX_PREFLIGHT_RETRIES, PREFLIGHT_RETRY_DELAY, RETRYABLE_PREFLIGHT_STAGES, GATES = core_gh.AUTO_RELEASE_SHA_RE, re.compile(r"^[0-9a-f]{8,40}$"), core_gh.AUTO_RELEASE_TERMINAL_STATUSES, core_gh.AUTO_RELEASE_MAX_PREFLIGHT_RETRIES, 30.0, ("preflight_live", "preflight", "preflight_checkout", "journal_unreadable", "state_unreadable", "start_journal_failed"), (("sim", ("node", "sim/run.cjs", "--seconds", "60", "--max-seed", "100")), ("replay", ("node", "replay/run.cjs", "--full")), ("golden", ("node", "evidence/golden-path/run.cjs")), ("staging", ("heavy", "bash", "staging/replay.sh", "{head}")))
RW_STATUS_CMD, TERMINAL_DEPLOY_STATES, IDLE_DEPLOY_STATES = core_gh.AUTO_RELEASE_RW_STATUS_CMD, core_gh.AUTO_RELEASE_TERMINAL_DEPLOY_STATES, core_gh.AUTO_RELEASE_IDLE_DEPLOY_STATES
_sha, _ts, _check_cmd = core_gh.auto_release_sha, core_gh.auto_release_ts, core_gh.auto_release_check_cmd
plan, daily_metric = core_gh.auto_release_plan, core_gh.auto_release_daily_metric
_fmt, format_dm, format_issue_table = core_gh.auto_release_fmt, core_gh.auto_release_format_dm, core_gh.auto_release_format_issue_table
_deploy_is_idle, _unrecovered = core_gh.auto_release_deploy_is_idle, core_gh.auto_release_unrecovered
def _read_enabled():
    if os.environ.get("AUTO_RELEASE", "").strip().lower() in ("0", "off", "false"): return False
    return tickets_config.load().get("autoRelease") not in (False, "off")
def enabled():
    try: return _read_enabled()
    except (OSError, ValueError) as exc: journal.emit("auto_release_config_error", "auto_release", repo=REPO, error=str(exc)); return False
def _rw_cmd(sha): return _check_cmd(["railway", "redeploy", "--commit", _sha(sha), "--project", PROJECT, "--environment", ENV_ID, "--service", SERVICE, "--yes"])
def _load_state():
    try: data = json.loads((Path(journal.journal_dir()) / "auto-release-state.json").read_text(encoding="utf-8"))
    except FileNotFoundError: return {}
    if not isinstance(data, dict): raise ValueError("invalid auto-release state")
    return data
def _mutate_state(fn):
    jdir = journal.journal_dir(); os.makedirs(jdir, exist_ok=True); path = os.path.join(jdir, "auto-release-state.json"); tmp = f"{path}.{os.getpid()}.tmp"
    with open(os.path.join(jdir, ".auto-release-state.lock"), "w") as lfh:
        fcntl.flock(lfh, fcntl.LOCK_EX); st = _load_state(); out = fn(st)
        with open(tmp, "w", encoding="utf-8") as fh: json.dump(st, fh, sort_keys=True); fh.flush(); os.fsync(fh.fileno())
        os.replace(tmp, path); return out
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
def _watch(head, secs, health_url, health_reader=None, sleep=time.sleep, mono=time.monotonic):
    read, end = (health_reader or ((lambda: _read_health(health_url)) if health_url else None)), mono() + secs
    while read is not None:
        h, lv = read(); got = h.get("sourceSha") if isinstance(h, dict) and isinstance(h.get("sourceSha"), str) else ""
        if not isinstance(lv, dict) or lv.get("live") is not False or not (got == head or (len(got) >= 8 and head.startswith(got))): return False
        if end - mono() <= 0: return True
        sleep(min(30.0, max(0.0, end - mono())))
    return False
def _check_serving(health_reader, h_url, prev, head, res, *, require_full=False):
    h, lv = (health_reader() if health_reader else (_read_health(h_url) if h_url else (None, None)))
    if not isinstance(h, dict) or not isinstance(lv, dict) or lv.get("live") is not False: return None, "preflight_live"
    serving = h.get("sourceSha") if isinstance(h.get("sourceSha"), str) else ""
    if SHA_RE.fullmatch(serving): prev = res["previous_sha"] = serving
    elif require_full or not (prev and SHORT_SHA_RE.fullmatch(serving) and prev.startswith(serving)): prev = res["previous_sha"] = None
    return (prev, None) if (prev is not None and prev != head) else (None, "preflight")
def _exec(stage, argv, *, dry_run=False, cwd=None, runner=None, timeout=900):
    cmd = _check_cmd(argv)
    if runner is not None: out = runner(stage, cmd); return cmd, (out if isinstance(out, bool) else (out[0] == 0 if isinstance(out, tuple) else getattr(out, "returncode", 1) == 0))
    if dry_run: return cmd, True
    try: return cmd, subprocess.run(cmd, cwd=cwd, env={**os.environ, "LIVE_TRADING": "0", "ALPACA_PAPER": "1"}, capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL).returncode == 0
    except (OSError, subprocess.SubprocessError): return cmd, False
def _journal_rows(cur_now=None):
    jdir, rows, disk_keys = Path(journal.journal_dir()), [], set()
    if jdir.exists():
        for name in sorted(os.listdir(jdir)):
            if not (name.startswith("events-") and name.endswith(".jsonl")): continue
            with open(jdir / name, encoding="utf-8") as fh:
                for line in fh:
                    try: r = json.loads(line)
                    except ValueError: continue
                    if isinstance(r, dict) and r.get("repo") == REPO and isinstance(r.get("head"), str): rows.append(r); disk_keys.add(json.dumps(r, sort_keys=True))
    for r in (journal.recent_rows(cur_now) if cur_now is not None else journal.recent_rows()):
        if isinstance(r, dict) and r.get("repo") == REPO and isinstance(r.get("head"), str) and json.dumps(r, sort_keys=True) not in disk_keys: rows.append(r)
    return rows
def _emit_durable(event, **fields):
    row = journal.emit(event, "auto_release", **fields)
    if row is None or not (isinstance(row, dict) and isinstance(row.get("ts"), (int, float))) or row.get("spooled"): return row
    jpath = journal.journal_path(row["ts"])
    try:
        found = False
        with open(jpath, "r+", encoding="utf-8") as fh:
            for line in fh:
                if not line.endswith("\n"): continue
                try: rec = json.loads(line)
                except ValueError: continue
                if isinstance(rec, dict) and rec.get("event") == event and rec.get("head") == row.get("head") and rec.get("ts") == row["ts"]: found = True
            fh.flush(); os.fsync(fh.fileno())
        dfd = os.open(os.path.dirname(jpath) or ".", os.O_RDONLY)
        try: os.fsync(dfd)
        finally: os.close(dfd)
        return row if found else None
    except (OSError, UnicodeError): return None
def _read_deploy_status():
    try: cp = subprocess.run(_check_cmd(RW_STATUS_CMD), capture_output=True, text=True, timeout=30, stdin=subprocess.DEVNULL); data = json.loads(cp.stdout or "") if cp.returncode == 0 else None
    except (OSError, subprocess.SubprocessError, ValueError): return None
    return data if (isinstance(data, list) and data and all(isinstance(d, dict) and isinstance(d.get("status"), str) for d in data)) else None
def _send_reports(res, runner, dm_sender, do_dm, do_issue):
    dm_ok, issue_ok = False, False
    if do_dm: ok, err = dm_sender(res["dm_line"]) if dm_sender else _send_dm(res["dm_line"]); dm_ok = bool(ok); (not ok and res.__setitem__("dm_error", err or "dm_failed"))
    if do_issue: issue_ok = _exec("report_issue", ["gh", "issue", "comment", str(REPORT_ISSUE), "-R", REPO, "--body", res["issue_table"]], runner=runner, timeout=60)[1]; (not issue_ok and res.__setitem__("issue_error", "issue_comment_failed"))
    return dm_ok, issue_ok
def _finish(res, dry_run, runner, dm_sender, report=True, now_fn=time.time, event="auto_release", report_dm=None, report_issue=None):
    if res["status"] == "passed": res["released_at"] = now_fn(); res["miss_to_fix_s"] = round(max(0.0, res["released_at"] - res["miss_at"]), 3) if isinstance(res.get("miss_at"), (int, float)) else res.get("miss_to_fix_s")
    res["dm_line"], res["issue_table"] = format_dm(res), format_issue_table(res)
    if dry_run: (report and print(res["dm_line"] + "\n" + res["issue_table"])); return res
    dm_ok, issue_ok = _send_reports(res, runner, dm_sender, (report if report_dm is None else report_dm), (report if report_issue is None else report_issue))
    emitted = _emit_durable(event, repo=REPO, head=res["head"], status=res["status"], failed_stage=res["failed_stage"], rolled_back=res["rolled_back"], prs=res["prs"], miss_to_fix_s=res["miss_to_fix_s"], released_at=res.get("released_at"), dm_error=res.get("dm_error"), issue_error=res.get("issue_error"), dm_sent=dm_ok, issue_sent=issue_ok)
    if emitted is None and event == "auto_release":
        if dm_ok or issue_ok: _emit_durable("auto_release_reported", repo=REPO, head=res["head"], dm_sent=dm_ok, issue_sent=issue_ok, dm_error=res.get("dm_error"), issue_error=res.get("issue_error"))
        res["journal_error"] = "journal_emit_failed"
        if res["status"] in ("passed", "rolled_back"): res["status"], res["failed_stage"] = "failed", "journal_finish_failed"
    return res
def run(batch, *, previous_sha=None, dry_run=False, repo_dir=None, health_url=None, watch_seconds=WATCH_SECONDS, runner=None, dm_sender=None, head_check=None, is_enabled=None, health_reader=None, now_fn=time.time, sleep=time.sleep, mono=time.monotonic):
    if not isinstance(batch, dict) or batch.get("repo", REPO) != REPO or isinstance(watch_seconds, bool) or not isinstance(watch_seconds, (int, float)) or not math.isfinite(watch_seconds) or watch_seconds < (0 if (dry_run or runner is not None or health_reader is not None) else WATCH_SECONDS): raise ValueError("invalid batch or watch_seconds")
    head, check_on, lock_fh, wt_dir, work_cwd, prev = _sha(batch.get("head")), (is_enabled or (_read_enabled if dry_run else enabled)), None, None, repo_dir, (_sha(previous_sha) if previous_sha is not None else ("0" * 40 if dry_run else None))
    h_url = health_url or (os.environ.get("AUTO_RELEASE_HEALTH_URL", "").strip() if runner is None else "") or None
    res = {"repo": REPO, "head": head, "previous_sha": prev, "prs": list(batch.get("prs") or ()), "miss_at": batch.get("miss_at"), "miss_to_fix_s": batch.get("miss_to_fix_s"), "status": "passed", "failed_stage": None, "rolled_back": False, "stages": [], "commands": [], "dry_run": bool(dry_run)}
    if not check_on(): res["status"], res["failed_stage"] = "skipped", "disabled"; return _finish(res, dry_run, runner, dm_sender, report=False, now_fn=now_fn, event="auto_release_skipped")
    if not dry_run:
        os.makedirs(journal.journal_dir(), exist_ok=True); lock_fh = open(os.path.join(journal.journal_dir(), ".auto-release.lock"), "w")
        try: fcntl.flock(lock_fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError: lock_fh.close(); res["status"], res["failed_stage"] = "busy", "lock"; return res
    try:
        try: jrows = [] if dry_run else _journal_rows()
        except (OSError, UnicodeError): res["status"], res["failed_stage"] = "failed", "journal_unreadable"; return _finish(res, dry_run, runner, dm_sender, now_fn=now_fn, event="auto_release_preflight_failed")
        open_heads, dm_done, issue_done, *_ = _unrecovered(jrows)
        if open_heads: res["status"], res["failed_stage"] = "failed", "blocked_unrecovered"; return _finish(res, dry_run, runner, dm_sender, report=False, report_dm=head not in dm_done, report_issue=head not in issue_done, now_fn=now_fn, event="auto_release_blocked")
        if not dry_run and (health_reader or h_url or runner is None):
            prev, err = _check_serving(health_reader, h_url, prev, head, res)
            if err: res["status"], res["failed_stage"] = "failed", err; return _finish(res, dry_run, runner, dm_sender, now_fn=now_fn, event="auto_release_preflight_failed")
        if not dry_run and (prev is None or prev == head): res["status"], res["failed_stage"] = "failed", "preflight"; return _finish(res, dry_run, runner, dm_sender, now_fn=now_fn, event="auto_release_preflight_failed")
        if not dry_run and runner is None:
            rdir, wt_dir, ok_add, got = (repo_dir or DEFAULT_REPO_DIR), tempfile.mkdtemp(prefix="auto-release-"), False, ""
            try:
                ok_add = subprocess.run(["git", "-C", rdir, "worktree", "add", "--detach", wt_dir, head], capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL).returncode == 0
                got = subprocess.run(["git", "-C", wt_dir, "rev-parse", "HEAD"], capture_output=True, text=True, timeout=30, stdin=subprocess.DEVNULL).stdout.strip() if ok_add else ""
            except (OSError, subprocess.SubprocessError): ok_add = False
            if not ok_add or got != head or not all((Path(wt_dir) / p).is_file() for p in ("staging/replay.sh", "bot1/canary.cjs")): res["status"], res["failed_stage"] = "failed", "preflight_checkout"; return _finish(res, dry_run, runner, dm_sender, now_fn=now_fn, event="auto_release_preflight_failed")
            work_cwd = wt_dir
        def step(stage, argv): cmd, ok = _exec(stage, argv, dry_run=dry_run, cwd=work_cwd, runner=runner); res["commands"].append((stage, cmd)); res["stages"].append((stage, "passed" if ok else "failed")); return ok
        for stage, tmpl in GATES:
            if not step(stage, [p.format(head=head) for p in tmpl]): res["status"], res["failed_stage"] = "gate_failed", stage; return _finish(res, dry_run, runner, dm_sender, now_fn=now_fn)
        still_on = check_on()
        if not still_on or (head_check is not None and head_check() != head): res["status"], res["failed_stage"] = ("aborted", "disabled") if not still_on else ("superseded", "superseded"); return _finish(res, dry_run, runner, dm_sender, now_fn=now_fn, event="auto_release_skipped" if not still_on else "auto_release")
        if not dry_run and h_url and health_reader is None:
            prev, err = _check_serving(None, h_url, prev, head, res, require_full=True)
            if err: res["status"], res["failed_stage"] = "failed", err; return _finish(res, dry_run, runner, dm_sender, now_fn=now_fn, event="auto_release_preflight_failed")
        if not dry_run and _emit_durable("auto_release_started", repo=REPO, head=head, previous_sha=prev, phase="deploy") is None:
            res["status"], res["failed_stage"] = "failed", "start_journal_failed"; return _finish(res, dry_run, runner, dm_sender, now_fn=now_fn, event="auto_release_preflight_failed")
        def rollback(failed):
            res["failed_stage"], ok_rb = failed, step("rollback", _rw_cmd(prev))
            if ok_rb and not dry_run and (health_reader or h_url): ok_rb = _watch(prev, 0, h_url, health_reader=health_reader, sleep=sleep)
            res["rolled_back"], res["status"] = ok_rb, ("rolled_back" if ok_rb else "rollback_failed"); return _finish(res, dry_run, runner, dm_sender, now_fn=now_fn)
        for stage, cmd in (("deploy", _rw_cmd(head)), ("canary", ["node", "bot1/canary.cjs", "--post-release", "--sha", head, "--channel", CANARY_CHANNEL])):
            if not step(stage, cmd): return rollback(stage)
        watch_ok = step("watch", ["watch", head, str(int(watch_seconds))]) if (runner is not None or dry_run) else _watch(head, watch_seconds, h_url, health_reader=health_reader, sleep=sleep, mono=mono); (runner is None and not dry_run and res["stages"].append(("watch", "passed" if watch_ok else "failed")))
        if not watch_ok: return rollback("watch")
        if not dry_run: _emit_durable("auto_release_verified", repo=REPO, head=head, previous_sha=prev)
        return _finish(res, dry_run, runner, dm_sender, now_fn=now_fn)
    finally:
        if wt_dir:
            try: subprocess.run(["git", "-C", repo_dir or DEFAULT_REPO_DIR, "worktree", "remove", "--force", wt_dir], capture_output=True, timeout=60, stdin=subprocess.DEVNULL)
            except (OSError, subprocess.SubprocessError): pass
        if lock_fh: lock_fh.close()
def _verify_serving_head(head, prev, h_url, *, repo_dir=None, watch_seconds=WATCH_SECONDS, runner=None, health_reader=None, sleep=time.sleep, mono=time.monotonic, check_on=enabled, idle_check=None):
    wt_dir, work_cwd = None, repo_dir
    try:
        if runner is None:
            rdir, wt_dir, ok_add, got = (repo_dir or DEFAULT_REPO_DIR), tempfile.mkdtemp(prefix="auto-release-"), False, ""
            try:
                ok_add = subprocess.run(["git", "-C", rdir, "worktree", "add", "--detach", wt_dir, head], capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL).returncode == 0
                got = subprocess.run(["git", "-C", wt_dir, "rev-parse", "HEAD"], capture_output=True, text=True, timeout=30, stdin=subprocess.DEVNULL).stdout.strip() if ok_add else ""
            except (OSError, subprocess.SubprocessError): ok_add = False
            if not ok_add or got != head or not (Path(wt_dir) / "bot1/canary.cjs").is_file(): return "failed", "reconcile_checkout", False
            work_cwd = wt_dir
        canary_ok = _exec("canary", ["node", "bot1/canary.cjs", "--post-release", "--sha", head, "--channel", CANARY_CHANNEL], cwd=work_cwd, runner=runner)[1]
        watch_ok = (_exec("watch", ["watch", head, str(int(watch_seconds))], cwd=work_cwd, runner=runner)[1] if runner is not None else _watch(head, watch_seconds, h_url, health_reader=health_reader, sleep=sleep, mono=mono)) if canary_ok else False
        if idle_check is not None and not idle_check(): return "failed", "reconcile_deploy_active", False
        if canary_ok and watch_ok: return "passed", None, False
        failed = "canary" if not canary_ok else "watch"
        if not check_on(): return "failed", "disabled", False
        if _emit_durable("auto_release_rollback_started", repo=REPO, head=head, previous_sha=prev, failed_stage=failed) is None: return "failed", "reconcile_journal_failed", False
        if not (isinstance(prev, str) and SHA_RE.fullmatch(prev) and prev != head): return "rollback_failed", failed, False
        ok_rb = _exec("rollback", _rw_cmd(prev), cwd=work_cwd, runner=runner)[1]
        if ok_rb and (health_reader or h_url): ok_rb = _watch(prev, 0, h_url, health_reader=health_reader, sleep=sleep, mono=mono)
        return ("rolled_back", failed, True) if ok_rb else ("rollback_failed", failed, False)
    finally:
        if wt_dir:
            try: subprocess.run(["git", "-C", repo_dir or DEFAULT_REPO_DIR, "worktree", "remove", "--force", wt_dir], capture_output=True, timeout=60, stdin=subprocess.DEVNULL)
            except (OSError, subprocess.SubprocessError): pass
            try: (os.path.isdir(wt_dir) and os.rmdir(wt_dir))
            except OSError: pass
def _reconcile_open(jdir, h_url, health_reader, deploy_status_reader, verify, repo_dir, watch_seconds, runner, check_on, do_rep, dry_run, sleep, mono, resolved_rids, rep_flag):
    lock_fh, lpath = None, os.path.join(jdir, ".auto-release.lock")
    if not dry_run or os.path.exists(lpath):
        try: (not dry_run and os.makedirs(jdir, exist_ok=True)); lock_fh = open(lpath, "r" if dry_run else "a+"); fcntl.flock(lock_fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError: (lock_fh and lock_fh.close()); return {"status": "failed", "failed_stage": "reconcile_deploy_active", "resolved": []}
    try:
        try: open_heads, _, _, verified, rb_failed, rep_dm, rep_issue, pending_reports = _unrecovered(_journal_rows())
        except (OSError, UnicodeError): return {"status": "failed", "failed_stage": "journal_unreadable", "resolved": []}
        if do_rep and pending_reports: rep_flag[0] = True
        if not open_heads: return {"status": "reconciled", "dry_run": bool(dry_run), "resolved": []} if rep_flag[0] else {"status": "clean", "resolved": []}
        resolved, rb_ret = [], None
        if open_heads:
            def read_deploy():
                try: return deploy_status_reader() if deploy_status_reader is not None else _read_deploy_status()
                except (OSError, subprocess.SubprocessError, ValueError): return None
            st1 = read_deploy()
            if not _deploy_is_idle(st1): return {"status": "failed", "failed_stage": "reconcile_deploy_active", "resolved": []}
            h, lv = (health_reader() if health_reader else (_read_health(h_url) if h_url else (None, None))); serving = h.get("sourceSha") if isinstance(h, dict) and isinstance(h.get("sourceSha"), str) else ""
            if not isinstance(lv, dict) or lv.get("live") is not False or not SHA_RE.fullmatch(serving): return {"status": "failed", "failed_stage": "reconcile_health", "resolved": []}
            def same_idle(): st2 = read_deploy(); return _deploy_is_idle(st2) and (not (isinstance(st1, list) and isinstance(st2, list)) or st1 == st2)
            for head, prev in open_heads.items():
                v_rb, extra, target_sha = False, {}, serving
                if serving == head:
                    if head in verified: outcome = "passed"
                    elif not verify or dry_run: return {"status": "failed", "failed_stage": "reconcile_unverified", "head": head, "serving": serving, "resolved": resolved}
                    elif not check_on(): return {"status": "failed", "failed_stage": "disabled", "head": head, "serving": serving, "resolved": resolved}
                    else:
                        v_status, v_fail, v_rb = _verify_serving_head(head, prev, h_url, repo_dir=repo_dir, watch_seconds=watch_seconds, runner=runner, health_reader=health_reader, sleep=sleep, mono=mono, check_on=check_on, idle_check=same_idle)
                        if v_status in ("failed", "rollback_failed"): return {"status": "failed", "failed_stage": (v_fail if v_status == "failed" else "reconcile_rollback_failed"), "head": head, "serving": serving, "resolved": resolved, **({"failed_check": v_fail, "rolled_back": False} if v_status == "rollback_failed" else {})}
                        if v_status == "passed" and _emit_durable("auto_release_verified", repo=REPO, head=head, previous_sha=prev) is None: return {"status": "failed", "failed_stage": "reconcile_journal_failed", "head": head, "resolved": resolved}
                        outcome, extra, target_sha = v_status, ({"failed_stage": v_fail} if v_rb else {}), (prev if v_rb else serving)
                elif prev and serving == prev: outcome = "rolled_back" if (head in rb_failed or head in verified) else "aborted_before_deploy"
                else: return {"status": "failed", "failed_stage": "reconcile_mismatch", "head": head, "serving": serving, "resolved": resolved}
                need_rep = bool(do_rep and outcome in ("passed", "rolled_back") and not (head in rep_dm and head in rep_issue))
                rid = f"{head}:{os.getpid()}:{time.time_ns()}"
                rec_meta = {"report_pending": need_rep, "report_id": rid, "dm_sent": head in rep_dm, "issue_sent": head in rep_issue} if (do_rep and outcome in ("passed", "rolled_back")) else {}
                if not dry_run and _emit_durable("auto_release_reconciled", repo=REPO, head=head, previous_sha=prev, outcome=outcome, serving_sha=target_sha, **extra, **rec_meta) is None: return {"status": "failed", "failed_stage": "reconcile_journal_failed", "head": head, "resolved": resolved}
                resolved.append({"head": head, "outcome": outcome, "serving_sha": target_sha, **extra}); resolved_rids.add(rid)
                if need_rep: rep_flag[0] = True
                if v_rb: rb_ret = {"status": "rolled_back", "failed_stage": extra["failed_stage"], "head": head, "rolled_back": True}; break
        return {**rb_ret, "resolved": resolved} if rb_ret is not None else {"status": "reconciled", "dry_run": bool(dry_run), "resolved": resolved}
    finally: (lock_fh and lock_fh.close())
def _drain_pending_reports(jdir, runner, dm_sender, dry_run, resolved, resolved_rids):
    rlfh, rlpath = None, os.path.join(jdir, ".auto-release-report.lock")
    if not dry_run or os.path.exists(rlpath):
        try: (not dry_run and os.makedirs(jdir, exist_ok=True)); rlfh = open(rlpath, "r" if dry_run else "a+"); fcntl.flock(rlfh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError: (rlfh and rlfh.close()); return {"status": "failed", "failed_stage": "reconcile_report_active"}
    try:
        try: pending_reports = _unrecovered(_journal_rows())[-1]
        except (OSError, UnicodeError): return {"status": "failed", "failed_stage": "journal_unreadable"}
        rep_fail = None
        for rid, info in pending_reports.items():
            head = info.get("head", rid); entry = {"head": head, "outcome": info["outcome"], "serving_sha": info["serving_sha"], **({"failed_stage": info["failed_stage"]} if info.get("failed_stage") else {})}
            if dry_run:
                if rid not in resolved_rids: resolved.append(entry); resolved_rids.add(rid)
                continue
            rres = {"head": head, "status": info["outcome"], "prs": [], "failed_stage": info.get("failed_stage"), "rolled_back": info["outcome"] == "rolled_back", "miss_to_fix_s": None}; rres["dm_line"], rres["issue_table"] = format_dm(rres), format_issue_table(rres)
            dm_sent, issue_sent, need_issue, rep_emitted = info["dm_sent"], info["issue_sent"], (not info["issue_sent"]), None
            if not dm_sent:
                dm_ok, _ = _send_reports(rres, runner, dm_sender, True, False)
                if dm_ok: dm_sent = True; rep_emitted = _emit_durable("auto_release_reported", repo=REPO, head=head, report_id=rid, dm_sent=True, issue_sent=issue_sent, dm_error=None, issue_error=None)
            if need_issue:
                _, issue_ok = _send_reports(rres, runner, dm_sender, False, True)
                if issue_ok: issue_sent = True
            if need_issue or not dm_sent: rep_emitted = _emit_durable("auto_release_reported", repo=REPO, head=head, report_id=rid, dm_sent=dm_sent, issue_sent=issue_sent, dm_error=rres.get("dm_error"), issue_error=rres.get("issue_error"))
            rep_meta = {"dm_sent": dm_sent, "issue_sent": issue_sent, "dm_error": rres.get("dm_error"), "issue_error": rres.get("issue_error")}
            if not (dm_sent and issue_sent):
                if rep_fail is None: rep_fail = {"status": "failed", "failed_stage": "reconcile_report_failed", "head": head, "outcome": info["outcome"], **rep_meta, **({"journal_error": "journal_emit_failed"} if rep_emitted is None else {})}
            elif rep_emitted is None:
                if rep_fail is None: rep_fail = {"status": "failed", "failed_stage": "reconcile_journal_failed", "head": head}
            elif rid not in resolved_rids: resolved.append(entry); resolved_rids.add(rid)
        return rep_fail
    finally: (rlfh and rlfh.close())
def reconcile(*, health_url=None, health_reader=None, deploy_status_reader=None, verify=False, repo_dir=None, watch_seconds=WATCH_SECONDS, runner=None, dm_sender=None, is_enabled=None, report=None, dry_run=False, sleep=time.sleep, mono=time.monotonic):
    if isinstance(watch_seconds, bool) or not isinstance(watch_seconds, (int, float)) or not math.isfinite(watch_seconds) or watch_seconds < (0 if (dry_run or runner is not None or health_reader is not None) else WATCH_SECONDS): raise ValueError("invalid watch_seconds")
    h_url, check_on, do_rep, jdir, resolved_rids, rep_flag = (health_url or (os.environ.get("AUTO_RELEASE_HEALTH_URL", "").strip() if health_reader is None else "") or None), (is_enabled or enabled), (dm_sender is not None if report is None else bool(report)), journal.journal_dir(), set(), [False]
    res = _reconcile_open(jdir, h_url, health_reader, deploy_status_reader, verify, repo_dir, watch_seconds, runner, check_on, do_rep, dry_run, sleep, mono, resolved_rids, rep_flag)
    if not rep_flag[0]: return res
    rep_fail = _drain_pending_reports(jdir, runner, dm_sender, dry_run, res["resolved"], resolved_rids)
    return res if res["status"] == "failed" else ({**rep_fail, "resolved": res["resolved"]} if rep_fail is not None else res)
def _journal_state(cur_now, fallback_ts=None):
    return core_gh.auto_release_journal_state(_journal_rows(cur_now), journal.recent_rows(cur_now), fallback_ts)
def record_and_schedule(repo, number, head, *, issue=None, merged_at=None, miss_at=None, landed_base=None, dry_run=False, spawner=None):
    if repo != REPO or dry_run or not enabled() or landed_base != "main": return None
    oid, ts = _sha(head), (time.time() if merged_at is None else _ts(merged_at)); entry = {"repo": REPO, "branch": "main", "head": oid, "pr": number, "merged_at": ts, **({"miss_at": _ts(miss_at)} if miss_at is not None else {})}
    _mutate_state(lambda st: st.__setitem__("pending", [m for m in st.get("pending") or () if isinstance(m, dict)] + ([] if any(isinstance(m, dict) and m.get("head") == oid and m.get("pr") == number for m in st.get("pending") or ()) else [entry])))
    cmd = [sys.executable, str(Path(__file__).resolve()), "--drain"]; (spawner(cmd) if spawner is not None else subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)); return {"status": "scheduled", "merge": entry}
def drain_due(*, wait=True, dry_run=False, now_fn=None, sleep=None, **kw):
    now_fn, sleep = (now_fn or time.time), (sleep or time.sleep)
    if dry_run:
        if not _read_enabled(): return []
        cur_now, results, prev = now_fn(), [], kw.pop("previous_sha", None)
        pending = [m for m in _load_state().get("pending") or () if isinstance(m, dict)]; seen, _, _, last_ok = _journal_state(None, cur_now)
        for batch in plan(pending):
            if batch["head"] in seen or batch["started_at"] + BATCH_WINDOW > cur_now: continue
            res = run(batch, previous_sha=(prev or last_ok), dry_run=True, now_fn=now_fn, sleep=sleep, **kw); results.append(res)
            if res["status"] != "passed": break
            prev = res.get("head") or batch["head"]
        return results
    if not enabled(): return []
    os.makedirs(journal.journal_dir(), exist_ok=True); dlfh = open(os.path.join(journal.journal_dir(), ".auto-release-drain.lock"), "w")
    try:
        try: fcntl.flock(dlfh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError: return []
        results, retries, prev = [], {}, kw.pop("previous_sha", None)
        while enabled():
            cur_now = now_fn(); pending = [m for m in _load_state().get("pending") or () if isinstance(m, dict)]; seen, _, _, last_ok = _journal_state(None, cur_now); all_batches = plan(pending); batches = [b for b in all_batches if b["head"] not in seen]
            if not batches:
                if pending:
                    drop = seen | {m["head"] for b in all_batches if b["head"] in seen for m in b["merges"]}
                    _mutate_state(lambda s, drop=drop: s.__setitem__("pending", [m for m in s.get("pending") or () if isinstance(m, dict) and m.get("head") not in drop]))
                break
            batch = batches[0]; rem = batch["started_at"] + BATCH_WINDOW - cur_now
            if rem > 0:
                if not wait: break
                sleep(rem); continue
            res = run(batch, previous_sha=(prev or last_ok), now_fn=now_fn, sleep=sleep, **kw); results.append(res)
            if res["status"] in TERMINAL_STATUSES: done = {m["head"] for m in batch["merges"]}; _mutate_state(lambda s, drop=done: s.__setitem__("pending", [m for m in s.get("pending") or () if isinstance(m, dict) and m.get("head") not in drop]))
            if res["status"] != "passed":
                retryable = res.get("status") == "busy" or (res.get("status") == "failed" and res.get("failed_stage") in RETRYABLE_PREFLIGHT_STAGES)
                if wait and retryable and retries.get(batch["head"], 0) + 1 < MAX_PREFLIGHT_RETRIES:
                    retries[batch["head"]] = retries.get(batch["head"], 0) + 1; sleep(PREFLIGHT_RETRY_DELAY * retries[batch["head"]]); continue
                break
            prev = res.get("head") or batch["head"]
        return results
    finally: dlfh.close()
def after_merge(repo, number, head, issue=None, merged_at=None, miss_at=None, dry_run=False, now=None, flush=False, **kw):
    if repo != REPO or dry_run or not enabled(): return None
    if kw.get("runner") is None:
        cp = subprocess.run(["gh", "pr", "view", str(number), "-R", repo, "--json", "state,baseRefName,mergeCommit,mergedAt"], capture_output=True, text=True, timeout=30, stdin=subprocess.DEVNULL)
        info = json.loads(cp.stdout or "{}") if cp.returncode == 0 else {}
        oid = (info.get("mergeCommit") or {}).get("oid") if isinstance(info, dict) else None
        if not isinstance(info, dict) or info.get("state") != "MERGED" or info.get("baseRefName") != "main" or not isinstance(oid, str) or not SHA_RE.fullmatch(oid): return None
        return record_and_schedule(repo, number, oid, issue=issue, merged_at=info.get("mergedAt") or merged_at, miss_at=miss_at, landed_base="main", dry_run=dry_run)
    ts, cur_now, prev = (time.time() if merged_at is None else _ts(merged_at)), (time.time() if now is None else _ts(now)), kw.pop("previous_sha", None); seen, non_main, merges, last_ok = _journal_state(cur_now, ts); result = None
    if (number, head) not in non_main and not any(m["head"] == head and m.get("pr") == number for m in merges): merges.append({"repo": REPO, "branch": "main", "head": _sha(head), "pr": number, "merged_at": ts, **({"miss_at": _ts(miss_at)} if miss_at is not None else {})})
    for batch in plan(merges):
        if batch["head"] in seen: continue
        if not flush and cur_now - batch["started_at"] < BATCH_WINDOW: return {"status": "queued", "batch": batch}
        result = run(batch, previous_sha=(prev or last_ok), dry_run=dry_run, **kw); (result["status"] in TERMINAL_STATUSES and seen.add(result["head"]))
        if result["status"] != "passed": return result
        prev = last_ok = result["head"]
    return result
def main(argv=None):
    p = argparse.ArgumentParser(prog="auto_release"); [p.add_argument(f, **kw) for f, kw in (("--merges", {}), ("--drain", {"action": "store_true"}), ("--reconcile", {"action": "store_true"}), ("--verify", {"action": "store_true"}), ("--dry-run", {"action": "store_true"}), ("--previous-sha", {}), ("--repo-dir", {}), ("--health-url", {}), ("--watch-seconds", {"type": int, "default": WATCH_SECONDS}))]; a = p.parse_args(argv)
    try:
        if sum(bool(x) for x in (a.drain, a.reconcile, a.merges is not None)) != 1: raise ValueError("pass exactly one of --merges, --drain, or --reconcile")
        if a.verify and not a.reconcile: raise ValueError("--verify is only valid with --reconcile")
        if not a.dry_run and a.watch_seconds < WATCH_SECONDS: raise ValueError(f"watch_seconds must be at least {WATCH_SECONDS}")
        if a.reconcile:
            rec = reconcile(health_url=a.health_url, verify=a.verify, repo_dir=a.repo_dir, watch_seconds=a.watch_seconds, report=True, dry_run=a.dry_run)
            if rec["status"] in ("clean", "reconciled"): return 0
            print(f"auto_release: reconcile {rec['status']} ({rec.get('failed_stage') or 'unknown'})", file=sys.stderr); return 1
        if a.drain:
            final = {r.get("head") or i: r for i, r in enumerate(drain_due(dry_run=a.dry_run, previous_sha=a.previous_sha, repo_dir=a.repo_dir, health_url=a.health_url, watch_seconds=a.watch_seconds))}
            return 0 if all(r["status"] == "passed" and not r.get("dm_error") and not r.get("issue_error") for r in final.values()) else 1
        batches, prev = plan(json.loads(Path(a.merges).read_text(encoding="utf-8"))), a.previous_sha
        if not batches: raise ValueError("no eligible alpha-agent main merges")
        for b in batches:
            r = run(b, previous_sha=prev, dry_run=a.dry_run, repo_dir=a.repo_dir, health_url=a.health_url, watch_seconds=a.watch_seconds)
            if r["status"] != "passed" or r.get("dm_error") or r.get("issue_error"): return 1
            prev = r["head"]
        return 0
    except (OSError, ValueError) as exc: print(f"auto_release: {exc}", file=sys.stderr); return 1
if __name__ == "__main__": sys.exit(main())
