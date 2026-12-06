"""Poll alpha-agent /internal/incidents, dedupe by id, open issues and start Neon."""
from contextlib import contextmanager
from datetime import datetime
import fcntl, json, math, os, re, subprocess, sys, tempfile, time
from http import client as http_client
from pathlib import Path
from urllib import error as url_error, parse as url_parse, request as url_request
_BIN = str(Path(__file__).resolve().parent)
if _BIN not in sys.path: sys.path.insert(0, _BIN)
import gh_gateway, journal
TARGET_REPO, DEFAULT_STATE, OPEN_LABELS, TICKET_BIN, POLL_INTERVAL, FETCH_TIMEOUT, CMD_TIMEOUT, MAX_BODY, MAX_BUNDLE, RECONCILE_LIMIT = "shyamsivakumar/alpha-agent", "~/.local/state/mac-ops/incident-filer.json", "stage:todo,priority:1,type:standard,builder:neon", Path(__file__).with_name("ticket"), 300, 10, 120, 2 << 20, 6000, 100
_SECRET_RE = re.compile(r"(?:gh[pousr]_[A-Za-z0-9_]+|sk-[A-Za-z0-9_-]{8,}|Bearer\s+\S+|x-internal-token\s*[:=]\s*\S+)", re.I)
_ID_RE, _KIND_RE, _ISO_RE = re.compile(r"^[A-Za-z0-9._:/-]{1,120}$"), re.compile(r"^[a-z][a-z0-9_.-]{0,63}$"), re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|[+-]\d{2}:\d{2})$")
class _NoRedirect(url_request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl): raise url_error.HTTPError(req.full_url, code, "redirect refused", headers, fp)
class _SpawnError(OSError): pass
def state_path(path=None): return Path(path or os.environ.get("COORD_INCIDENT_STATE") or DEFAULT_STATE).expanduser()
def _configured_token(token=None): return (token if token is not None else os.environ.get("PAPER_INTERNAL_READ_TOKEN", "")).strip()
def _issue_num(repo, url):
    m = re.fullmatch(rf"https://github\.com/{re.escape(repo)}/issues/([1-9][0-9]*)", str(url or "").strip())
    return int(m.group(1)) if m else None
def _scrub(text, token=""):
    s = str(text or "")
    if token:
        for needle in (token, json.dumps(token)[1:-1], url_parse.quote(token, safe=""), url_parse.quote_plus(token)):
            if needle: s = s.replace(needle, "[redacted]")
        if token in url_parse.unquote(s): s = url_parse.unquote(s).replace(token, "[redacted]")
        if token in url_parse.unquote_plus(s): s = url_parse.unquote_plus(s).replace(token, "[redacted]")
    s = _SECRET_RE.sub("[redacted]", s)
    if _SECRET_RE.search(url_parse.unquote(s)): s = _SECRET_RE.sub("[redacted]", url_parse.unquote(s))
    return s.replace("```", "'''")
def _emit(event, repo, **kw): return journal.emit(event, "incident_filer", repo=repo, **kw)
def _exec(runner, cmd): return runner(cmd, timeout=CMD_TIMEOUT) if runner is not None else subprocess.run(cmd, capture_output=True, text=True, timeout=CMD_TIMEOUT)
def _exec_open(runner, cmd):
    if runner is not None:
        try: return runner(cmd, timeout=CMD_TIMEOUT)
        except OSError as exc: raise (_SpawnError(f"{type(exc).__name__}: {exc}") if not isinstance(exc, ChildProcessError) else exc) from exc
    try: proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    except OSError as exc: raise _SpawnError(f"{type(exc).__name__}: {exc}") from exc
    try: out, err = proc.communicate(timeout=CMD_TIMEOUT)
    except subprocess.TimeoutExpired: proc.kill(); proc.communicate(); raise
    return subprocess.CompletedProcess(cmd, proc.returncode, out, err)
def _read_state(path, *, repo=TARGET_REPO, incident_id=None):
    try:
        if not path.exists(): return {"last_poll": 0.0, "seen": {}}
        data = json.loads(path.read_text(encoding="utf-8")); lp = data.get("last_poll", 0.0) if isinstance(data, dict) else None
        if not isinstance(data, dict) or not isinstance(data.get("seen"), dict) or isinstance(lp, bool) or not isinstance(lp, (int, float)) or not math.isfinite(lp): raise ValueError("malformed state")
        return {"last_poll": float(lp), "seen": dict(data["seen"])}
    except (OSError, ValueError) as exc: _emit("incident_state_unreadable", repo, reason=type(exc).__name__, **({"incident_id": incident_id} if incident_id else {})); return None
def _write_state(path, state):
    path.parent.mkdir(parents=True, exist_ok=True); fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".incident-filer.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh: json.dump(state, fh, sort_keys=True); fh.flush(); os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp): os.unlink(tmp)
        raise
@contextmanager
def _lock(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.with_name(path.name + ".lock").open("a", encoding="utf-8") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        try: yield
        finally: fcntl.flock(fh, fcntl.LOCK_UN)
def _has_secret(text, tok):
    s = str(text or "")
    tok_json = json.dumps(tok)[1:-1] if tok else ""
    return any(_SECRET_RE.search(v) or (tok and (tok in v or tok_json in v)) for v in (s, url_parse.unquote(s), url_parse.unquote_plus(s)))
def _valid_incident(row, *, token=None):
    if not isinstance(row, dict): return None
    iid, kind, b, cnt, first, last, tok = row.get("id"), row.get("kind"), row.get("bundle"), row.get("count", 1), row.get("firstSeenAt"), row.get("lastSeenAt"), _configured_token(token)
    if not (isinstance(iid, str) and _ID_RE.fullmatch(iid) and ".." not in iid and isinstance(kind, str) and _KIND_RE.fullmatch(kind) and type(cnt) is int and 1 <= cnt <= 10**9 and isinstance(first, str) and _ISO_RE.fullmatch(first) and isinstance(last, str) and _ISO_RE.fullmatch(last) and isinstance(b, dict) and isinstance(b.get("posts"), list) and b.get("expected") is not None and b.get("actual") is not None): return None
    bundle_json = json.dumps({k: v for k, v in b.items() if k != "replayCommand"}, indent=2, sort_keys=True)
    return None if any(_has_secret(v, tok) for v in (iid, kind, str(cnt), first, last, str(b["expected"]), str(b["actual"]), bundle_json, f"Incident {kind}: {iid}")) else (iid, kind, cnt, first, last, bundle_json)
def poll(rows, *, state_file=None, token=None):
    items = rows.get("incidents") if isinstance(rows, dict) else rows
    if not isinstance(items, (list, tuple)) or (state := _read_state(state_path(state_file))) is None: return []
    seen = set(state["seen"])
    return [row for row in items if (parsed := _valid_incident(row, token=token)) and parsed[0] not in seen and not seen.add(parsed[0])]
def issue_body(incident, *, token=None):
    tok = _configured_token(token)
    if not (parsed := _valid_incident(incident, token=tok)): raise ValueError("invalid incident payload")
    iid, kind, cnt, first, last, bundle_json = parsed
    if len(bundle_json) > MAX_BUNDLE: raise ValueError("incident bundle exceeds limit")
    cmd = f"node bot1/incidents/verify.cjs --incident {iid}"
    return (f"<!-- incident-id: {iid} -->\n## Goal and why\nAuto-filed incident `{iid}` (`{kind}`, count={cnt}, firstSeenAt={first}, lastSeenAt={last}).\n\n## Context\nExpected: `{_scrub(incident['bundle']['expected'], tok)}` | Actual: `{_scrub(incident['bundle']['actual'], tok)}`\n\n```json\n{_scrub(bundle_json, tok)}\n```\n\n## Scope and non-goals\nIn:\n- `bot1/`\n- `replay/`\n\nOut:\n- live trading, secrets, paid services, force push\n\n## Design fit\nFix root cause without weakening checks.\n\n## Blocked by\nNone.\n\n"
            f"## Acceptance and proof\n- Replay command fails on origin/main and exits 0 on head.\n\nProof command:\n```\n{cmd}\n```\nExpected red signature: FAIL|Error|mismatch|exit|AssertionError\n\n## Empirical proof\nBe empirical. Prove it empirically.\n- Run `{cmd}` red on origin/main and green on head; run `timeout 900 bash scripts/check.sh` on head.\n\n## CI\n`timeout 900 bash scripts/check.sh`\n\n## Must not cause\nDuplicate orders, live trading mutations, or leaked secrets.\n\n## Data/secrets and stop conditions\nPaper only; no secrets read or printed.\n\n## Failure behavior\nFail closed on malformed inputs; preserve existing refusal reasons.\n\n## Rollback\nRevert the PR.\n\n## Gate\nAstra.\n\n## Finish\nPR body: `Refs #ISSUE`, `Builder check: PASS <head>`, and replay proof output.\n")
def _start_issue(state, path, iid, num, url, repo, runner, token=""):
    if _has_secret(iid, token) or (isinstance((entry := state["seen"].get(iid)), dict) and _has_secret(str(entry.get("kind", "")), token)):
        _emit("incident_start_failed", repo, ticket=num, reason="persisted entry contains secret"); return {"id": "[redacted]", "issue": num, "url": url, "started": False}
    try: res = _exec(runner, [sys.executable, str(TICKET_BIN), "start", f"{repo}#{num}"]); started, err = res.returncode == 0, (res.stderr or res.stdout or f"exit {res.returncode}").strip()
    except (OSError, subprocess.SubprocessError) as exc: started, err = False, f"{type(exc).__name__}: {exc}"
    if started: state["seen"][iid]["started"] = True; _write_state(path, state); _emit("incident_started", repo, ticket=num, incident_id=iid, builder="neon")
    else: _emit("incident_start_failed", repo, ticket=num, incident_id=iid, reason=_scrub(err, token)[:200])
    return {"id": iid, "issue": num, "url": url, "started": started}
def _parse_ts(value):
    if not isinstance(value, str) or not _ISO_RE.fullmatch(value): return None
    try: return datetime.fromisoformat(value[:-1] + "+00:00" if value.endswith("Z") else value).timestamp()
    except ValueError: return None
def _list_issues(repo, runner):
    cmd = ["gh", "issue", "list", "-R", repo, "--state", "all", "--limit", str(RECONCILE_LIMIT), "--json", "number,url,body,createdAt"]
    res = _exec(runner, cmd) if runner is not None else gh_gateway.run(cmd, timeout=CMD_TIMEOUT, fresh=True, caller_name="incident_filer")
    if res.returncode != 0: raise ValueError((res.stderr or res.stdout or f"exit {res.returncode}").strip())
    data = json.loads(res.stdout)
    if not isinstance(data, list) or any(not isinstance(row, dict) or type(row.get("number")) is not int or _issue_num(repo, row.get("url")) != row["number"] or not isinstance(row.get("body"), str) or _parse_ts(row.get("createdAt")) is None for row in data): raise ValueError("invalid issue list")
    return data
def _matching_issue(issues, marker):
    hits = [(row["number"], row["url"].strip()) for row in issues if row["body"].lstrip("\ufeff").splitlines()[:1] == [marker]]
    return "ambiguous" if len(hits) > 1 else (hits[0] if hits else None)
def reconcile_pending(*, state_file=None, repo=TARGET_REPO, runner=None, now=None, token=None):
    path, tok = state_path(state_file), _configured_token(token)
    try:
        with _lock(path):
            if (state := _read_state(path, repo=repo)) is None: return []
            pending = {k: v for k, v in state["seen"].items() if isinstance(v, dict) and v.get("pending")}
    except OSError as exc: _emit("incident_state_unreadable", repo, reason=type(exc).__name__); return []
    if not pending: return []
    try: issues = _list_issues(repo, runner)
    except (OSError, ValueError, subprocess.SubprocessError) as exc: _emit("incident_reconcile_failed", repo, count=len(pending), reason=_scrub(f"{type(exc).__name__}: {exc}", tok)[:200]); return []
    oldest, results = (min(_parse_ts(row["createdAt"]) for row in issues) if issues else None), []
    for iid, snap in pending.items():
        if _has_secret(iid, tok) or _has_secret(str(snap.get("kind", "")), tok): _emit("incident_reconcile_failed", repo, reason="persisted entry contains secret"); continue
        match, filed_at, ts = _matching_issue(issues, f"<!-- incident-id: {iid} -->"), snap.get("filed_at", 0.0), time.time() if now is None else float(now)
        if match == "ambiguous": _emit("incident_reconcile_failed", repo, incident_id=_scrub(iid, tok), reason="ambiguous marker match"); continue
        try:
            with _lock(path):
                if (st := _read_state(path, repo=repo)) is None: continue
                cur = st["seen"].get(iid)
                if not (isinstance(cur, dict) and cur.get("pending") and cur.get("filed_at") == filed_at): continue
                if _has_secret(str(cur.get("kind", "")), tok): _emit("incident_reconcile_failed", repo, reason="persisted entry contains secret"); continue
                if match is not None:
                    num, url = match; st["seen"][iid] = {"issue": num, "url": url, "kind": cur.get("kind", ""), "first_seen_at": cur.get("first_seen_at", ""), "filed_at": filed_at, "started": False}; _write_state(path, st)
                    _emit("incident_reconciled", repo, ticket=num, incident_id=iid, outcome="found"); results.append(_start_issue(st, path, iid, num, url, repo, runner, tok))
                elif isinstance(filed_at, (int, float)) and not isinstance(filed_at, bool) and math.isfinite(filed_at) and ts - filed_at >= POLL_INTERVAL and (len(issues) < RECONCILE_LIMIT or (oldest is not None and oldest <= filed_at - 60)):
                    st["seen"].pop(iid, None); _write_state(path, st); _emit("incident_reconciled", repo, incident_id=iid, outcome="cleared")
        except OSError as exc: _emit("incident_state_unreadable", repo, incident_id=_scrub(iid, tok), reason=type(exc).__name__)
    return results
def file(incident, *, state_file=None, repo=TARGET_REPO, runner=None, now=None, token=None):
    tok = _configured_token(token)
    if not (parsed := _valid_incident(incident, token=tok)): _emit("incident_invalid", repo, reason="invalid incident payload"); return None
    iid, kind, _, first, _, bundle_json = parsed
    if len(bundle_json) > MAX_BUNDLE: _emit("incident_oversize", repo, incident_id=iid, reason=f"bundle {len(bundle_json)} > {MAX_BUNDLE}"); return None
    path, body = state_path(state_file), issue_body(incident, token=tok)
    try:
        with _lock(path):
            if (state := _read_state(path, repo=repo, incident_id=iid)) is None: return None
            if (prev := state["seen"].get(iid)) is not None: return _start_issue(state, path, iid, int(prev["issue"]), prev.get("url", ""), repo, runner, tok) if isinstance(prev, dict) and prev.get("issue") and not prev.get("started") and not prev.get("pending") else None
            ts = time.time() if now is None else float(now)
            state["seen"][iid] = {"pending": True, "kind": kind, "first_seen_at": first, "filed_at": ts, "started": False}; _write_state(path, state)
            try:
                opened = _exec_open(runner, [sys.executable, str(TICKET_BIN), "open", "--repo", repo, "--title", f"Incident {kind}: {iid}"[:140], "--body", body, "--label", OPEN_LABELS])
                out = json.loads(opened.stdout) if opened.returncode == 0 else None; num, clear, err = (_issue_num(repo, out.get("url")) if isinstance(out, dict) else None), opened.returncode == 2, (opened.stderr or opened.stdout or f"exit {opened.returncode}").strip()
            except _SpawnError as exc: num, clear, err = None, True, str(exc)
            except (OSError, ValueError, subprocess.SubprocessError) as exc: num, clear, err = None, False, f"{type(exc).__name__}: {exc}"
            if num is None:
                if clear: state["seen"].pop(iid, None); _write_state(path, state)
                _emit("incident_open_failed", repo, incident_id=iid, kind=kind, pending=not clear, reason=_scrub(err, tok)[:200]); return None
            url = out["url"].strip(); state["seen"][iid] = {"issue": num, "url": url, "kind": kind, "first_seen_at": first, "filed_at": ts, "started": False}; _write_state(path, state)
            _emit("incident_filed", repo, ticket=num, incident_id=iid, kind=kind, first_seen_at=first, filed_at=ts); return _start_issue(state, path, iid, num, url, repo, runner, tok)
    except OSError as exc: _emit("incident_state_unreadable", repo, incident_id=iid, reason=type(exc).__name__); return None
def fetch_incidents(url, *, token=None, timeout=FETCH_TIMEOUT, opener=None):
    parsed = url_parse.urlparse(str(url or ""))
    if parsed.scheme not in ("http", "https") or not parsed.netloc or any(ch.isspace() for ch in str(url)) or (parsed.scheme == "http" and token and (parsed.hostname or "").lower() not in ("127.0.0.1", "localhost", "::1")): raise ValueError("invalid URL")
    with (opener or url_request.build_opener(_NoRedirect).open)(url_request.Request(url, headers={"Accept": "application/json", **({"x-internal-token": token} if token else {})}, method="GET"), timeout=timeout) as resp: raw = resp.read(MAX_BODY + 1)
    if len(raw) > MAX_BODY or not isinstance(payload := json.loads(raw.decode("utf-8")), dict) or not isinstance(payload.get("incidents"), list): raise ValueError("invalid incidents payload")
    return payload["incidents"]
def incident_pass(*, url=None, token=None, state_file=None, now=None, force=False, opener=None, runner=None):
    if os.environ.get("COORD_INCIDENT_FILER") == "off": return []
    ts, path, endpoint = time.time() if now is None else float(now), state_path(state_file), (url if url is not None else os.environ.get("COORD_INCIDENTS_URL", "")).strip()
    if not endpoint: _emit("incident_poll_failed", TARGET_REPO, reason="missing COORD_INCIDENTS_URL"); return []
    try:
        with _lock(path):
            if (state := _read_state(path)) is None or (not force and state["last_poll"] > 0 and ts - state["last_poll"] < POLL_INTERVAL): return []
    except OSError as exc: _emit("incident_state_unreadable", TARGET_REPO, reason=type(exc).__name__); return []
    tok = _configured_token(token)
    try: rows = fetch_incidents(endpoint, token=tok or None, opener=opener)
    except (OSError, ValueError, url_error.URLError, TimeoutError, http_client.HTTPException) as exc: _emit("incident_poll_failed", TARGET_REPO, reason=_scrub(f"{type(exc).__name__}: {exc}", tok)[:200]); return []
    try:
        with _lock(path):
            if (state := _read_state(path)) is None: return []
            state["last_poll"] = ts; _write_state(path, state); retry_ids = [k for k, v in state["seen"].items() if isinstance(v, dict) and v.get("issue") and not v.get("started") and not v.get("pending")]
    except OSError as exc: _emit("incident_state_unreadable", TARGET_REPO, reason=type(exc).__name__); return []
    results = reconcile_pending(state_file=path, repo=TARGET_REPO, runner=runner, now=now, token=tok)
    results.extend(r for inc in poll(rows, state_file=path, token=tok) if (r := file(inc, state_file=path, runner=runner, now=now, token=tok)))
    for iid in retry_ids:
        try:
            with _lock(path):
                if (st := _read_state(path)) and isinstance((e := st["seen"].get(iid)), dict) and e.get("issue") and not e.get("started") and not e.get("pending"): results.append(_start_issue(st, path, iid, int(e["issue"]), e.get("url", ""), TARGET_REPO, runner, tok))
        except OSError as exc: _emit("incident_state_unreadable", TARGET_REPO, incident_id=_scrub(iid, tok), reason=type(exc).__name__)
    return results
