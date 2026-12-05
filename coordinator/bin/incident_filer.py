"""Poll alpha-agent /internal/incidents, dedupe by id, open issues and start Neon."""
from contextlib import contextmanager
import fcntl, json, math, os, re, subprocess, sys, tempfile, time
from pathlib import Path
from urllib import error as url_error, parse as url_parse, request as url_request
_BIN = str(Path(__file__).resolve().parent)
if _BIN not in sys.path: sys.path.insert(0, _BIN)
import journal
TARGET_REPO, DEFAULT_STATE = "shyamsivakumar/alpha-agent", "~/.local/state/mac-ops/incident-filer.json"
POLL_INTERVAL, FETCH_TIMEOUT, CMD_TIMEOUT, MAX_BODY = 300, 10, 120, 2 << 20
OPEN_LABELS, TICKET_BIN = "stage:todo,priority:1,type:standard,builder:neon", Path(__file__).with_name("ticket")
_ISSUE_URL_RE, _SECRET_RE = re.compile(r"/issues/([1-9][0-9]*)$"), re.compile(r"(?:gh[pousr]_[A-Za-z0-9_]+|sk-[A-Za-z0-9_-]{8,}|Bearer\s+\S+|x-internal-token\s*[:=]\s*\S+)", re.I)
def state_path(path=None): return Path(path or os.environ.get("COORD_INCIDENT_STATE") or DEFAULT_STATE).expanduser()
def _scrub(text, token=""): return _SECRET_RE.sub("[redacted]", str(text or "").replace(token, "[redacted]") if token else str(text or "")).replace("```", "'''")
def _line(val): return val.strip() if isinstance(val, str) and val.strip() and "\n" not in val and "\r" not in val else None
def _emit(event, repo, **kw): return journal.emit(event, "incident_filer", repo=repo, **kw)
def _read_state(path, *, repo=TARGET_REPO, incident_id=None):
    try:
        if not path.exists(): return {"last_poll": 0.0, "seen": {}}
        data = json.loads(path.read_text(encoding="utf-8"))
        lp = data.get("last_poll", 0.0) if isinstance(data, dict) else None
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
def _valid_incident(row):
    if not isinstance(row, dict): return None
    iid, kind, b = _line(row.get("id")), _line(row.get("kind")), row.get("bundle")
    replay = _line(b.get("replayCommand")) if isinstance(b, dict) else None
    return (iid, kind, replay) if iid and kind and replay and isinstance(b.get("posts"), list) and b.get("expected") is not None and b.get("actual") is not None else None
def poll(rows, *, state_file=None):
    items = rows.get("incidents") if isinstance(rows, dict) else rows
    if not isinstance(items, (list, tuple)) or (state := _read_state(state_path(state_file))) is None: return []
    seen, fresh = set(state["seen"]), []
    for row in items:
        if (parsed := _valid_incident(row)) and parsed[0] not in seen: seen.add(parsed[0]); fresh.append(row)
    return fresh
def issue_body(incident):
    if not (parsed := _valid_incident(incident)): raise ValueError("invalid incident payload")
    iid, kind, replay = parsed; bundle, safe = _scrub(json.dumps(incident["bundle"], indent=2, sort_keys=True))[:6000], _scrub(replay)
    return (f"## Goal and why\nAuto-filed incident `{_scrub(iid)}` (`{_scrub(kind)}`, count={incident.get('count', 1)}, firstSeenAt={incident.get('firstSeenAt')}, lastSeenAt={incident.get('lastSeenAt')}).\n\n"
            f"## Context\nExpected: `{_scrub(incident['bundle']['expected'])}` | Actual: `{_scrub(incident['bundle']['actual'])}`\n\n```json\n{bundle}\n```\n\n"
            "## Scope and non-goals\nIn:\n- `bot1/`\n- `replay/`\n\nOut:\n- live trading, secrets, paid services, force push\n\n## Design fit\nFix root cause without weakening checks.\n\n## Blocked by\nNone.\n\n"
            f"## Acceptance and proof\n- Replay command fails on origin/main and exits 0 on head.\n\nProof command:\n```\n{safe}\n```\nExpected red signature: FAIL|Error|mismatch|exit|AssertionError\n\n"
            f"## Empirical proof\nBe empirical. Prove it empirically.\n- Run `` {safe} `` red on origin/main and green on head; run `timeout 900 bash scripts/check.sh` on head.\n\n"
            "## CI\n`timeout 900 bash scripts/check.sh`\n\n## Must not cause\nDuplicate orders, live trading mutations, or leaked secrets.\n\n## Data/secrets and stop conditions\nPaper only; no secrets read or printed.\n\n"
            "## Failure behavior\nFail closed on malformed inputs; preserve existing refusal reasons.\n\n## Rollback\nRevert the PR.\n\n## Gate\nAstra.\n\n## Finish\nPR body: `Refs #ISSUE`, `Builder check: PASS <head>`, and replay proof output.\n")
def file(incident, *, state_file=None, repo=TARGET_REPO, runner=None, now=None):
    if not (parsed := _valid_incident(incident)): _emit("incident_invalid", repo, reason="invalid incident payload"); return None
    iid, kind, _ = parsed; path, ts = state_path(state_file), time.time() if now is None else float(now)
    run = runner or (lambda cmd, timeout=CMD_TIMEOUT: subprocess.run(cmd, capture_output=True, text=True, timeout=timeout))
    with _lock(path):
        if (state := _read_state(path, repo=repo, incident_id=iid)) is None or iid in state["seen"]: return None
        try:
            opened = run([sys.executable, str(TICKET_BIN), "open", "--repo", repo, "--title", _scrub(f"Incident {kind}: {iid}")[:140], "--body", issue_body(incident), "--label", OPEN_LABELS], timeout=CMD_TIMEOUT)
            out = json.loads(opened.stdout) if opened.returncode == 0 else None
            match = _ISSUE_URL_RE.search(str(out.get("url") or "")) if isinstance(out, dict) else None
            err = "" if match else (opened.stderr or opened.stdout or f"exit {opened.returncode}").strip()
        except (OSError, ValueError, subprocess.SubprocessError) as exc: match, err = None, f"{type(exc).__name__}: {exc}"
        if not match: _emit("incident_open_failed", repo, incident_id=iid, kind=kind, reason=_scrub(err)[:200]); return None
        num, url = int(match.group(1)), out["url"]
        state["seen"][iid] = {"issue": num, "url": url, "kind": kind, "first_seen_at": incident.get("firstSeenAt"), "filed_at": ts, "started": False}; _write_state(path, state)
        _emit("incident_filed", repo, ticket=num, incident_id=iid, kind=kind, first_seen_at=incident.get("firstSeenAt"), filed_at=ts)
        try: res = run([sys.executable, str(TICKET_BIN), "start", f"{repo}#{num}"], timeout=CMD_TIMEOUT); started, err = res.returncode == 0, (res.stderr or res.stdout or f"exit {res.returncode}").strip()
        except (OSError, subprocess.SubprocessError) as exc: started, err = False, f"{type(exc).__name__}: {exc}"
        if started: state["seen"][iid]["started"] = True; _write_state(path, state); _emit("incident_started", repo, ticket=num, incident_id=iid, builder="neon")
        else: _emit("incident_start_failed", repo, ticket=num, incident_id=iid, reason=_scrub(err)[:200])
        return {"id": iid, "issue": num, "url": url, "started": started}
def fetch_incidents(url, *, token=None, timeout=FETCH_TIMEOUT, opener=None):
    parsed = url_parse.urlparse(str(url or ""))
    if parsed.scheme not in ("http", "https") or not parsed.netloc or any(ch.isspace() for ch in str(url)): raise ValueError("invalid URL")
    with (opener or url_request.urlopen)(url_request.Request(url, headers={"Accept": "application/json", **({"x-internal-token": token} if token else {})}, method="GET"), timeout=timeout) as resp: raw = resp.read(MAX_BODY + 1)
    if len(raw) > MAX_BODY: raise ValueError("payload exceeds limit")
    payload = json.loads(raw.decode("utf-8"))
    if not isinstance(payload, dict) or not isinstance(payload.get("incidents"), list): raise ValueError("missing incidents list")
    return payload["incidents"]
def incident_pass(*, url=None, token=None, state_file=None, now=None, force=False, opener=None, runner=None):
    if os.environ.get("COORD_INCIDENT_FILER") == "off": return []
    ts, path, endpoint = time.time() if now is None else float(now), state_path(state_file), (url if url is not None else os.environ.get("COORD_INCIDENTS_URL", "")).strip()
    if not endpoint: _emit("incident_poll_failed", TARGET_REPO, reason="missing COORD_INCIDENTS_URL"); return []
    with _lock(path):
        if (state := _read_state(path)) is None or (not force and state["last_poll"] > 0 and ts - state["last_poll"] < POLL_INTERVAL): return []
    tok = token if token is not None else os.environ.get("PAPER_INTERNAL_READ_TOKEN", "").strip()
    try: rows = fetch_incidents(endpoint, token=tok or None, opener=opener)
    except (OSError, ValueError, url_error.URLError, TimeoutError) as exc: _emit("incident_poll_failed", TARGET_REPO, reason=_scrub(f"{type(exc).__name__}: {exc}", tok)[:200]); return []
    with _lock(path):
        if (state := _read_state(path)) is None: return []
        state["last_poll"] = ts; _write_state(path, state)
    return [r for inc in poll(rows, state_file=path) if (r := file(inc, state_file=path, runner=runner, now=ts))]
