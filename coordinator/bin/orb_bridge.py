"""Translate existing launch/read calls to Amp orb jobs (Refs #1240)."""
from contextlib import contextmanager
import fcntl, json, os, re, subprocess, sys, threading, time
from pathlib import Path
from hashlib import sha256
from concurrent.futures import ThreadPoolExecutor
import orb_dispatch as orb
from coord_logs import redact

WRITE_LOCK = threading.Lock(); _IN_FLIGHT_LOCK = threading.Lock(); _IN_FLIGHT = set()
LOCAL = {"CineJar", "catalouge", "openscan", "recoup", "tunerise", "mac-ops"}


read_rows = orb.read_rows

def receipts(): return read_rows("dispatch-receipts.json")[1]
def registry(job=None, *, strict=False): return read_rows(job or "orb-projects.json", strict=strict)


class BuilderReadDeferred(RuntimeError):
    pass


_ABSENT_TRANSCRIPT = {
    "amp threads exited 1",
    "orb transcript unavailable",
    "no mirror",
    "no transcript",
    "no such transcript",
    "unknown thread",
    "thread not found",
    "mirror not found",
    "transcript not found",
}


def require_transcript_absence(diagnostic):
    if (diagnostic or "").strip() not in _ABSENT_TRANSCRIPT:
        raise BuilderReadDeferred("orb builder read deferred") from None


def recorded_model(thread):
    row = registry()[1].get(thread)
    model = row.get("model") if isinstance(row, dict) else None
    return model.strip() or None if isinstance(model, str) else None


def read_builder_model(thread):
    try:
        orb.transcript(provider_thread(thread))
    except orb.RateLimited:
        raise BuilderReadDeferred("orb builder read deferred (rate limited)") from None
    except orb.OrbError as error:
        require_transcript_absence(str(error))
    except (AttributeError, TypeError):
        raise BuilderReadDeferred("orb builder read deferred (invalid transcript)") from None
    return recorded_model(thread)


def remember(thread, project_id, title=None, state=None, model=None, gate_report=None, instance=None, wait=None,
             selection_model=None, native=None, request=None, reserve=False, receipt=False, unacknowledged=False, unregistered_retries=None, reclaim_unregistered=False):
    end = None if wait is None else time.monotonic() + wait  # a read passes its remaining deadline
    if not WRITE_LOCK.acquire(timeout=-1 if end is None else max(0.0, wait)):
        raise orb.OrbError("the orb registry lock is busy")
    try:
        path, _ = registry(thread) if receipt else registry()
        with open(str(path) + ".lock", "a") as lock:
            while True:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | (0 if end is None else fcntl.LOCK_NB))
                    break
                except BlockingIOError:
                    if time.monotonic() >= end:
                        raise orb.OrbError("the orb registry lock is busy") from None
                    time.sleep(0.05)
            path, rows = read_rows(path.name, strict=True)
            prior = rows.get(thread)
            prior = prior if isinstance(prior, dict) else {}
            if reserve and thread in rows:
                if prior.get("projectId") != project_id:
                    raise orb.OrbError("runner request belongs to another project")
                if prior.get("state") != "retryable":
                    if not (reclaim_unregistered and _can_reclaim(prior, thread)):
                        return False
                    unregistered_retries = 1
            if prior.get("gateReport") or (gate_report is None and prior.get("state") in {"completed", "failed", "local"}):
                return
            row = {"projectId": project_id, "title": title, "state": state or "running"}
            if gate_report is not None:
                row["gateReport"] = redact(gate_report)
            # The launch selection is kept so failures name their reviewer and drains enforce maxConcurrent.
            for field, value in (("model", model), ("providerInstanceId", instance), ("selectionModel", selection_model)):
                kept = value.strip() if isinstance(value, str) and value.strip() else prior.get(field)
                if isinstance(kept, str) and kept.strip():
                    row[field] = kept.strip()
            row.update({key: value or prior[key] for key, value in (("nativeThread", native), ("clientRequestId", request))
                        if value or prior.get(key)})
            if native is None and (unacknowledged or prior.get("unacknowledged")):
                row["unacknowledged"] = True
            retries = unregistered_retries if unregistered_retries is not None else prior.get("unregisteredRetries")
            if type(retries) is int and retries > 0:
                row["unregisteredRetries"] = retries
            rows[thread] = row
            temp = Path(f"{path}.{os.getpid()}.tmp")
            with temp.open("w") as handle:
                json.dump(rows, handle)
                if gate_report is not None or orb.is_runner_job(thread):
                    handle.flush()
                    os.fsync(handle.fileno())
            os.replace(temp, path)
            return True
    finally:
        WRITE_LOCK.release()


def on():
    return os.environ.get("ORB_DISPATCH", "").lower() in {"1", "true", "yes"}


LAST_PLACEMENT = ""
_LOCAL_COUNTING = threading.local()


def _project_name(project):
    return ((project.get("repositoryIdentity") or {}).get("displayName") or project.get("title") or "").split("/")[-1]


def local_slots():
    path = Path(os.environ.get("COORDQ_DIR", os.path.expanduser("~/Code/coordinator/queue")), "config.json")
    try:
        text = path.read_text()
    except FileNotFoundError:
        return 4
    except OSError:
        return None
    try:
        cfg = json.loads(text)
        if not isinstance(cfg, dict):
            return None
        slots = int(cfg.get("localSlots", 4))
        return slots if slots > 0 else None
    except (TypeError, ValueError):
        return None


def _coordq():
    """Load the extensionless coordq executable as a module."""
    import importlib.util
    from importlib.machinery import SourceFileLoader
    path = Path(__file__).resolve().parent / "coordq"
    name = "coordq_placement"
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_loader(name, SourceFileLoader(name, str(path)))
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def _read_live_local():
    """Local (non-Amp) live thread count, or None when unreadable.

    Sets a thread-local so with_orbs skips Amp merges/transcript reads while
    counting local slots (coordq.live() otherwise includes Amp threads).
    """
    try:
        cq = _coordq()
        _LOCAL_COUNTING.active = True
        try:
            total = cq.live()
        finally:
            _LOCAL_COUNTING.active = False
        if total is None:
            return None
        return max(0, int(total))
    except Exception:
        _LOCAL_COUNTING.active = False
        return None


def _read_load():
    try:
        return os.getloadavg()[0]
    except (AttributeError, OSError):
        return None


def _placement_settings():
    try:
        settings = orb.read_settings()
    except (OSError, ValueError, RecursionError):
        return {}
    return settings if isinstance(settings, dict) else {}


def _ios_project(project, settings):
    project_id = project.get("id")
    if not isinstance(project_id, str) or not project_id:
        return None, None

    def registered(repos):
        return next(((repo, row) for repo, row in repos.items()
                     if isinstance(row, dict) and row.get("projectId") == project_id
                     and row.get("platform") == "ios"), None) if isinstance(repos, dict) else None

    if current := registered(settings.get("repos")):
        return current
    if project_id.startswith("mcp:"):
        try:
            defaults = Path(__file__).resolve().parents[1] / "config/tickets.json"
            known = registered(json.loads(defaults.read_text(encoding="utf-8"))["repos"])
        except (OSError, ValueError, KeyError, TypeError, RecursionError):
            known = None
        if known:
            return known[0], None
    return None, None


def _overflow_provider(settings=None):
    return orb.overflow_provider(_placement_settings() if settings is None else settings)

def _strict_journal_rows(journal, now):
    reader = getattr(journal, "recent_rows", None)
    if not callable(reader): return ()
    if getattr(reader, "__module__", None) != getattr(journal, "__name__", None) or not callable(getattr(journal, "journal_path", None)):
        return reader(now)
    prev = now - time.gmtime(now).tm_mday * 86400
    rows = []
    for path in sorted({journal.journal_path(prev), journal.journal_path(now)}):
        try:
            with open(path, encoding="utf-8") as handle:
                for line in handle:
                    if not line.strip(): continue
                    row = json.loads(line)
                    if not isinstance(row, dict): raise ValueError("journal row is not an object")
                    rows.append(row)
        except FileNotFoundError:
            continue
    return rows

def _orb_quota_cooled(settings, now=None):
    import journal
    now, provider = time.time() if now is None else now, _overflow_provider(settings)
    try:
        for row in _strict_journal_rows(journal, now):
            data = row.get("data") if isinstance(row, dict) and row.get("event") == "provider_exhausted" else None
            reset = data.get("reset_at") if isinstance(data, dict) and data.get("provider") == provider else None
            if type(reset) in (int, float) and reset == reset and now < reset < float("inf"): return True
    except (OSError, ValueError) as exc:
        print(f"orb quota cooldown unreadable ({type(exc).__name__}); placing locally", file=sys.stderr)
        return True
    return False

def _record_orb_quota_cooldown(error, settings, request=None, repo=None):
    import journal
    now, reset = time.time(), getattr(error, "reset_at", None)
    reset_at = reset if type(reset) in (int, float) and reset == reset and now < reset < float("inf") else now + 86400
    provider = _overflow_provider(settings)
    fields = journal.parse_request_id(request) if isinstance(request, str) and request else {}
    if repo and not fields.get("repo"): fields["repo"] = repo
    written = journal.emit("provider_exhausted", "orb_bridge", provider=provider, reset_at=reset_at,
                           reason=str(error), refusal_kind="quota_or_billing", **fields)
    if written is None:
        print(f"orb quota cooldown journal write failed for {provider}", file=sys.stderr)
    _log_placement("local", f"{provider} quota cooldown")


def _log_placement(where, reason):
    global LAST_PLACEMENT
    LAST_PLACEMENT = f"placed {where}: {reason}"
    try:
        import journal
        journal.emit("placement", "orb_bridge", where=where, reason=reason)
    except Exception:
        pass
    return where


def place(project, live_local, load, *, settings=None):
    overflow = "amp"
    settings = _placement_settings() if settings is None else settings
    ios_repo, ios = _ios_project(project, settings)
    if ios_repo:
        if ios is None:
            return _log_placement(None, "iOS launch settings unreadable")
        from route import place as route_place

        manifests = {overflow: {"workspace": "remote", "provider": "m1"}}
        where, reason = route_place({"platform": "ios"}, manifests, live_local=live_local,
                                    slots=None, load=load, cpus=1)
        return _log_placement(where, reason)
    if settings.get("RUNNER_PORT") is True:
        from route import place as route_place

        policy = settings.get("placement", {})
        pins = policy.get("localRepos", []) if isinstance(policy, dict) else None
        providers = policy.get("providers", {}) if isinstance(policy, dict) else None
        if (not isinstance(pins, list) or any(not isinstance(name, str) or not name.strip() for name in pins)
                or not isinstance(providers, dict) or any(not isinstance(value, str) for value in providers.values())):
            return _log_placement("local", "placement config unread")
        repo = project.get("repositoryIdentity")
        identities = [project.get(key) for key in ("id", "title", "workspaceRoot")]
        identities.append(repo.get("displayName") if isinstance(repo, dict) else None)
        cooled = orb.launch_recovery_on() and _orb_quota_cooled(settings)
        manifests = {"local": {"workspace": "local", "provider": providers.get("local")}}
        if not cooled: manifests[overflow] = {"workspace": "remote", "provider": providers.get(overflow)}
        rows = None
        if not orb.launch_recovery_on() and any(m.get("provider") for m in manifests.values()):
            from route import signals as route_signals
            try:
                rows = [r for r in route_signals() if not (isinstance(r, dict) and r.get("actor") == "orb_bridge"
                        and isinstance(r.get("data"), dict) and r["data"].get("refusal_kind") == "quota_or_billing")]
            except (OSError, ValueError, RecursionError):
                rows = ()
        try:
            slots = local_slots()
        except OverflowError:
            slots = None
        where, reason = route_place({"identities": identities}, manifests, live_local=live_local, slots=slots,
                                    load=load, cpus=os.cpu_count() or 1, local_repos=LOCAL.union(pins), rows=rows)
        if cooled and where == "local" and reason not in ("local repository", "slots unread", "load unread", "live unread"):
            reason = "learned provider pressure"
        return _log_placement(where, reason)
    name = _project_name(project) or project.get("id") or "?"
    if project.get("id") in LOCAL or _project_name(project) in LOCAL:
        return _log_placement("local", f"LOCAL {name}")
    slots = local_slots()
    if slots is None:
        return _log_placement("local", "slots unread")
    if load is None:
        return _log_placement("local", "load unread")
    if live_local is None:
        return _log_placement("local", "live unread")
    limit = 0.75 * (os.cpu_count() or 1)
    if live_local < slots and load < limit:
        return _log_placement("local", f"{live_local}/{slots} slots, load {load:.1f}")
    if orb.launch_recovery_on() and _orb_quota_cooled(settings):
        return _log_placement("local", "learned provider pressure")
    if load >= limit:
        return _log_placement(overflow, f"load {load:.1f}")
    return _log_placement(overflow, f"{live_local}/{slots} slots, load {load:.1f}")


def eligible(project, live_local=None, load=None):
    live = _read_live_local() if live_local is None else live_local
    load_v = _read_load() if load is None else load
    return place(project, live, load_v) == "amp"


def is_amp_thread(thread):
    return orb.amp_thread_detector()(thread)


def provider_thread(thread, info=None):
    if not orb.is_runner_job(thread):
        return thread
    info = registry()[1].get(thread) if info is None else info
    native = info.get("nativeThread") if isinstance(info, dict) else None
    if not native and (receipt := registry(thread)[1].get(thread)):
        native = receipt.get("nativeThread") if isinstance(receipt, dict) else None
    if not isinstance(native, str) or not re.fullmatch(r"T-[0-9A-Za-z-]+", native):
        raise orb.OrbError("runner job has no registered thread")
    return native


def _can_reclaim(row, job):
    retries = row.get("unregisteredRetries") if isinstance(row, dict) else None
    if not (isinstance(row, dict) and row.get("state") == "starting" and row.get("nativeThread") is None
            and row.get("unacknowledged") in (None, False) and (retries is None or (type(retries) is int and retries == 0))):
        return False
    return job not in read_rows(job, strict=True)[1]

def _reserved_err():
    err = orb.OrbError("runner job has no registered thread"); err.reserved_by_other = True; return err

def _inflight_lock(job):
    return registry()[0].parent / f".inflight-{job.replace(':', '_')}.lock"

def _is_in_flight(job):
    with _IN_FLIGHT_LOCK:
        if not job or job in _IN_FLIGHT: return bool(job)
    path = _inflight_lock(job)
    if not path.exists(): return False
    try:
        with open(path, "r+") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB); fcntl.flock(lock, fcntl.LOCK_UN); return False
    except OSError: return True

@contextmanager
def _inflight_guard(job):
    if not job: yield; return
    with _IN_FLIGHT_LOCK:
        if job in _IN_FLIGHT: raise _reserved_err()
        _IN_FLIGHT.add(job)
    try:
        path = _inflight_lock(job); path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a+") as lock:
            try: fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError: raise _reserved_err() from None
            try: yield
            finally: fcntl.flock(lock, fcntl.LOCK_UN)
    finally:
        with _IN_FLIGHT_LOCK: _IN_FLIGHT.discard(job)

def _save_native(job, project, title, native):
    try: remember(job, project, title, native=native)
    except (OSError, orb.OrbError): remember(job, project, title, native=native, receipt=True)

def start_runner_job(job, request, args, model, root, repo, selection, *, reclaim_unregistered=False, local_if_absent=False, claim_local_on_quota=False):
    project, title = args.get("projectId"), args.get("title")
    fields = dict(instance=selection.get("instanceId"), selection_model=selection.get("model"))
    native = None
    with _inflight_guard(job):
        if job and (reclaim_unregistered or local_if_absent):
            prior = registry(strict=True)[1].get(job)
            if isinstance(prior, dict) and prior.get("projectId") == project:
                if prior.get("state") == "local": return None
                if prior.get("nativeThread"): native = provider_thread(job, prior)
                elif _can_reclaim(prior, job):
                    try: found = orb.find_thread_by_title(orb.job_tag(job))
                    except orb.OrbError:
                        remember(job, project, title, "starting", unacknowledged=True)
                        raise orb.OrbError("runner job has no registered thread") from None
                    if found:
                        native = provider_thread(job, {"nativeThread": found})
                        _save_native(job, project, title, native)
                    elif local_if_absent:
                        remember(job, project, title, "local")
                        return None
                elif local_if_absent and prior.get("state") == "retryable":
                    remember(job, project, title, "local")
                    return None
            if local_if_absent and native is None: raise _reserved_err()
        if native is None:
            if job and not remember(job, project, title, "starting", model=model, request=request, reserve=True, reclaim_unregistered=reclaim_unregistered, **fields):
                if registry(strict=True)[1].get(job, {}).get("state") == "local": return None
                try: native = provider_thread(job)
                except orb.OrbError as err: err.reserved_by_other = True; raise
            else:
                tok = orb._LAUNCH_TAG.set(orb.job_tag(job) if job and orb.launch_recovery_on() else None)
                try: result = orb.launch(str(args.get("message", "")), model, root, **({"repo": repo} if repo else {}))
                except orb.QuotaRefused:
                    if job: remember(job, project, title, "local" if claim_local_on_quota else "retryable")
                    raise
                except orb.LaunchRefused:
                    if job: remember(job, project, title, "retryable")
                    raise
                except orb.OrbError:
                    if job: remember(job, project, title, "starting", unacknowledged=True)
                    raise
                finally: orb._LAUNCH_TAG.reset(tok)
                thread = orb.extract_thread_id(result)
                if not job:
                    remember(thread, project, title, model=result.get("model") or model, **fields)
                    return orb.native_reply(thread, project)
                native = provider_thread(job, {"nativeThread": thread})
                _save_native(job, project, title, native)
    return orb.amp_launch_reply(job, native, project)


def read_runner_job(job, head, info, timeout):
    native = provider_thread(job, info)
    try:
        result = orb.transcript(native, timeout=timeout)
    except orb.OrbError as error:
        raise type(error)(str(error).replace(native, job)) from None
    outcome = {"done": "finished", "failed": "failed", "running": None}[result["state"]]
    return dict(state="ended" if outcome else "running", final=result["text"].replace(native, job) or None,
                head=head, evidence={"outcome": outcome} if outcome else {})

def stop_runner_job(job):
    info = registry()[1].get(job)
    native = provider_thread(job, info)
    terminal = {"completed", "failed", "archived"}
    if info.get("state") in terminal or info.get("gateReport") or (_cache_get(job) or {}).get("status") in terminal:
        return {"status": "no_active_run"}
    orb._run(["threads", "archive", native], timeout=10)
    status = read_thread(job, timeout=10)["thread"]["status"]
    if status in terminal:
        return {"status": "no_active_run"}
    if status != "running":
        raise orb.OrbError("runner stop could not confirm the thread state")
    remember(job, info.get("projectId"), info.get("title"), "archived")
    return {"status": "interrupted"}


def gate_head(key):
    match = re.match(r"gate:[^:]+:([a-f0-9]{40})(?::|$)", key)
    return match[1] if match else None


def verdict_checks_head(report, head):
    """The CHECK names this head; the verdict it supports is the last line, so a
    last-round report may put its open-findings count between the two."""
    every = [line.strip() for line in report.splitlines() if line.strip()]
    lines, checks = every[-3:], [line for line in every if line.startswith("CHECK: ")]
    check = checks[0] if len(checks) == 1 and checks[0] in lines else ""
    verdict = lines[-1] if lines else ""
    return check == f"CHECK: FAIL {head}" and verdict == "VERDICT: FAIL" or check == f"CHECK: PASS {head}" and verdict in {"VERDICT: PASS", "VERDICT: FAIL"}


def thread_result(thread, status, text="", **fields):
    return {"thread": {"threadId": thread, "status": status, **fields},
            "items": [{"type": "assistant_message", "text": text}] if text else []}


CACHE_LOCK = threading.Lock()
_CACHE_MAX = 500


def _read_ttl():
    try:
        value = float(os.environ.get("ORB_READ_TTL", "25"))
        return value if value == value and value != float("inf") and value >= 0 else 25.0
    except ValueError:
        return 25.0


def _validated_cached(thread, status, text, head, known):
    if head and any(line.strip().startswith("VERDICT: ") for line in text.splitlines()[-3:]):
        if not verdict_checks_head(text, head):
            return thread_result(thread, "preparing", "Amp gate verdict does not identify the requested head", **known)
    return thread_result(thread, status, text, **known)


def _cache_get(thread):
    entry = read_rows("orb-read-cache.json")[1].get(thread)
    if (isinstance(entry, dict) and entry.get("status") in {"running", "completed", "failed"}
            and isinstance(entry.get("text"), str) and type(entry.get("at")) in (int, float)):
        return entry
    return None


def _cache_put(thread, status, text):
    if status in {"completed", "failed"} and len(text) > 20000:
        return
    redacted = redact(text) if status in {"completed", "failed"} else ""
    if status in {"completed", "failed"} and len(redacted) > 20000:
        return
    if not CACHE_LOCK.acquire(timeout=0.2):
        return
    try:
        path, _ = read_rows("orb-read-cache.json")
        path.parent.mkdir(parents=True, exist_ok=True)
        end = time.monotonic() + 0.2
        with open(str(path) + ".lock", "a") as lock:
            while True:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= end:
                        return
                    time.sleep(0.02)
            _, rows = read_rows("orb-read-cache.json")
            prior = rows.get(thread)
            if isinstance(prior, dict) and prior.get("status") in {"completed", "failed"} and status == "running":
                return
            rows[thread] = {"status": status, "text": redacted, "at": time.time()}
            if len(rows) > _CACHE_MAX:
                rows = dict(sorted(rows.items(), key=lambda kv: kv[1].get("at", 0) if isinstance(kv[1], dict) else 0)[-_CACHE_MAX:])
            temp = Path(f"{path}.{os.getpid()}.{threading.get_ident()}.tmp")
            temp.write_text(json.dumps(rows))
            os.replace(temp, path)
    except OSError:
        return
    finally:
        CACHE_LOCK.release()


def read_thread(thread, head="", *, persist=True, timeout=120):
    """An Amp thread's read, with the head from the caller or from the gate key
    the row remembers. A validated report is stored so it outlives the thread."""
    info = registry()[1].get(thread)
    info = info if isinstance(info, dict) else {}
    head = head or gate_head(str(info.get("title") or ""))
    saved = info.get("gateReport")
    if isinstance(saved, str) and saved:
        if not head or verdict_checks_head(saved, head):
            return thread_result(thread, "completed", saved)
        return thread_result(thread, "preparing", "Amp gate verdict does not identify the requested head")
    known = {key: info[key] for key in ("model", "providerInstanceId") if info.get(key)}
    cached = _cache_get(thread) if info else None
    ttl = 0 if orb.is_runner_job(thread) else _read_ttl()
    if cached and (cached["status"] in {"completed", "failed"} or (ttl > 0 and -1.0 <= (time.time() - cached["at"]) < ttl)):
        return _validated_cached(thread, cached["status"], cached["text"], head, known)
    if info.get("state") == "archived":
        return thread_result(thread, "archived", **known)
    start = time.monotonic()
    try:
        result = read_runner_job(thread, head, info, timeout)
        status = {"finished": "completed", "failed": "failed"}.get(result["evidence"].get("outcome"), "running")
        text = result["final"] or ""
    except orb.RateLimited as error:
        # coordq reads `thread.error`, so the cooldown can name this reviewer.
        return thread_result(thread, "failed", "", error={"code": "rate_limited", "message": str(error)}, **known)
    except orb.ReadThrottled:
        fresh_info = registry()[1].get(thread)
        fresh_saved = fresh_info.get("gateReport") if isinstance(fresh_info, dict) else None
        if isinstance(fresh_saved, str) and fresh_saved:
            if not head or verdict_checks_head(fresh_saved, head):
                return thread_result(thread, "completed", fresh_saved)
            return thread_result(thread, "preparing", "Amp gate verdict does not identify the requested head")
        fresh_cached = _cache_get(thread) if info else None
        if fresh_cached and fresh_cached["status"] in {"completed", "failed"}:
            return _validated_cached(thread, fresh_cached["status"], fresh_cached["text"], head, known)
        if orb.is_runner_job(thread):
            return thread_result(thread, "preparing", **known)
        if persist and info:
            _cache_put(thread, "running", "")
        return thread_result(thread, "running", "", **known)
    except orb.ThreadNotFound as error:
        return thread_result(thread, "preparing", json.dumps({"code": "thread_not_found", "message": str(error)}), **known)
    except orb.OrbError as error:
        return thread_result(thread, "preparing", str(error), **known)
    except (AttributeError, KeyError, TypeError):
        return thread_result(thread, "preparing", "invalid Amp transcript", **known)
    saved_gate = False
    if head and any(line.strip().startswith("VERDICT: ") for line in text.splitlines()[-3:]):
        if not verdict_checks_head(text, head):
            return thread_result(thread, "preparing", "Amp gate verdict does not identify the requested head")
        if persist and status == "completed":
            try:
                remember(thread, info.get("projectId"), info.get("title"), "completed", gate_report=text,
                         wait=max(0.0, timeout - (time.monotonic() - start)))
                saved_gate = True
            except orb.OrbError as error:
                return thread_result(thread, "preparing", str(error), **known)
    if persist and info and not saved_gate and (status != "running" or not orb.is_runner_job(thread)):
        _cache_put(thread, status, text)
    return thread_result(thread, status, text, **known)


def archive_amp_thread(threads):
    try:
        try:
            subprocess.run([os.environ.get("AMP_BIN") or "amp", "top", "--stream-jsonl"], stdin=subprocess.DEVNULL,
                           stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=5)
            snapshots = []
        except subprocess.TimeoutExpired as exc:
            snapshots = (exc.output or b"").split(b"\n")
        snapshot = json.loads(snapshots[-2]) if len(snapshots) >= 3 else {}
        if snapshot.get("reconnecting") is not False or not isinstance(snapshot.get("threads"), list):
            raise ValueError("no connected Amp snapshot")
        idle = {row["id"]: row["working"] is False and row["executorConnected"] is False
                for row in snapshot["threads"]}
    except (OSError, ValueError, TypeError, AttributeError, KeyError):
        print("Amp archive deferred: active thread list unavailable; retry next pass")
        return []

    def archive(thread):
        try:
            native = provider_thread(thread)
            if re.fullmatch(r"T-[0-9A-Za-z-]+", native) and idle.get(native, True):
                orb._run(["threads", "archive", native], timeout=10)
                return thread
        except orb.OrbError as exc:
            print(f"Amp archive {thread} failed: {exc}; retry next pass")
        return None

    with ThreadPoolExecutor(max_workers=8) as pool:
        return list(filter(None, pool.map(archive, threads)))


def thread_rows(receipts, project_id=None, all_projects=False, statuses=None):
    rows, projects, seen, jobs = [], registry()[1], set(), []
    is_amp = orb.amp_thread_detector()
    for title, thread in sorted(receipts.items(), key=lambda row: len(row[0]), reverse=True):
        if not isinstance(thread, str) or not is_amp(thread) or thread in seen:
            continue
        seen.add(thread)
        info = projects.get(thread) or {}
        state = info.get("state") if isinstance(info, dict) else None
        if state is not None and (not isinstance(state, str) or state in {"completed", "failed"}):
            continue
        jobs.append((title, thread, info))
    for thread, info in projects.items():
        if not isinstance(thread, str) or thread in seen or not isinstance(info, dict) or not is_amp(thread):
            continue
        state = info.get("state")
        if state is not None and (not isinstance(state, str) or state in {"completed", "failed"}):
            continue
        if orb.is_runner_job(thread) and not (info.get("nativeThread") or thread in registry(thread)[1]):
            continue
        seen.add(thread)
        jobs.append((info.get("title") or thread, thread, info))
    with ThreadPoolExecutor(max_workers=8) as pool:
        responses = pool.map(lambda job: (job, call("t3_thread_read", {"threadId": job[1], "head": gate_head(job[0])})), jobs)
    live = {"running", "starting", "preparing", "queued", "waiting"}
    for (title, thread, info), result in responses:
        project = info.get("projectId") if isinstance(info, dict) else info
        shown = info.get("title") or title if isinstance(info, dict) else title
        if isinstance(result, dict) and result["thread"]["status"] in {"completed", "failed"}:
            remember(thread, project, shown, result["thread"]["status"])
        if not isinstance(result, dict) or result["thread"]["status"] not in live or result["thread"]["status"] not in (statuses or live):
            continue
        row = {"threadId": thread, "title": shown, "clientRequestId": title, "projectId": project}
        if isinstance(info, dict):
            row["clientRequestId"] = info.get("clientRequestId") or title
            inst = info.get("providerInstanceId")
            sel_model = info.get("selectionModel") or ("task/standard" if inst == "router" else info.get("model"))
            row.update({k: v for k, v in (("providerInstanceId", inst), ("model", sel_model)) if v})
        if not project_id and all_projects or project_id and project == project_id:
            rows.append(row)
    return rows


def with_orbs(text, receipts, args):
    if getattr(_LOCAL_COUNTING, "active", False):
        return text
    data = json.loads(text)
    rows = [] if args.get("cursor") else thread_rows(receipts, args.get("projectId"), args.get("allProjects", False), args.get("statuses"))
    needle = args.get("titleContains", "").lower()
    rows = [row for row in rows if needle in row["title"].lower()]
    data["total"] = data.get("total", len(data.get("threads", []))) + len(rows)
    data["threads"] = rows + data.get("threads", [])
    return json.dumps(data)


def _orb_model_id(model):
    model = model.split("/", 1)[1] if model.startswith("antigravity-acp/") else model
    model = model if "/" in model else {"gpt": "openai", "claude": "anthropic", "gemini": "google-vertex", "grok": "xai"}.get(model.split("-", 1)[0], "") + "/" + model
    return model if model.startswith(("openai/", "anthropic/", "google-vertex/", "xai/")) and model not in {"openai/gpt-6.1-terra", "openai/gpt-6.2-terra", "google-vertex/gemini-4-carbon"} else None


def _router_amp_model(route, gate=False, list_name="build", ignore_blocked=False):
    if gate: return os.environ.get("ORB_GATE_MODEL") or "openai/gpt-6.2-astra", None
    if os.environ.get("ORB_BUILDER_MODEL"): return os.environ["ORB_BUILDER_MODEL"], None
    try: import models as model_list
    except ImportError: return orb.BUILD_MODELS[0], None
    entry = model_list.router_entry(list_name)
    if entry:
        blocked = set() if ignore_blocked else model_list.blocked_identities()
        chain = [s for s in ((entry.get("chains") or {}).get(route) or (entry.get("chains") or {}).get("standard") or ()) if _orb_model_id(str(s))]
        step = next((s for s in chain if model_list.pi_identity(s) not in blocked), None)
        if step or chain: return (step, None) if step else (None, f"all router models for {list_name}:{route} are blocked")
    return orb.BUILD_MODELS[0], None


def amp_model(selection, gate=False, explicit=False, list_name="build", ignore_blocked=False):
    model = str((selection or {}).get("model") or "").strip() if isinstance(selection, dict) else ""
    if explicit and not model: return None, "an explicit modelSelection must contain a usable Amp model"
    if not model or model.startswith("task/"):
        model, err = _router_amp_model(model.split("/", 1)[1] if model.startswith("task/") else "standard", gate=gate, list_name=list_name, ignore_blocked=ignore_blocked)
        if err: return None, err
    resolved = _orb_model_id(model)
    if not resolved:
        return None, f"caller model {model!r} is not available on Amp"
    return resolved, None


def supports_selection(selection, gate=False, list_name="build", ignore_blocked=False):
    return amp_model(selection, gate=gate, explicit=True, list_name=list_name, ignore_blocked=ignore_blocked)[0] is not None

def _fallback_candidates(initial_model, initial_sel, list_name, task_type=None, gate=False):
    ordered, seen = [], set()
    try:
        import models as ml
        blocked, entries = ml.blocked_identities(), ml.in_order("review" if gate else list_name, task_type=task_type)
    except (ImportError, OSError, ValueError): return [(initial_model, initial_sel)]
    for entry in entries:
        if ml.entry_blocked(entry, blocked): continue
        sel = ml.selection_for(entry, task_type)
        specs = ([s for s in ((entry.get("chains") or {}).get(ml.chain_of(entry, task_type)) or ()) if ml.pi_identity(s) not in blocked]
                 if ml.is_router(entry) else [str(sel.get("model") or "").strip()])
        for spec in specs:
            resolved = _orb_model_id(str(spec))
            if resolved and resolved not in seen: seen.add(resolved); ordered.append((resolved, sel))
    pos = next((i for i, (m, _) in enumerate(ordered) if m == initial_model), None)
    return ordered[pos:] if pos is not None else [(initial_model, initial_sel), *ordered]

def _launch_with_fallback(managed, request, args, model, sel, root, repo, list_name, gate, reclaim, settings=None):
    is_review = gate or args.get("taskType") == "review" or str(request or "").startswith(("gate:", "prereview:", "review:", "vote:"))
    eff_list = list_name or ("review" if is_review else "fix" if args.get("taskType") == "fix" else "build")
    failures = []
    for idx, (cand_model, cand_sel) in enumerate(_fallback_candidates(model, sel, eff_list, args.get("taskType"), is_review)):
        try: return start_runner_job(managed, request, args, cand_model, root, repo, cand_sel, reclaim_unregistered=reclaim and idx == 0, claim_local_on_quota=True)
        except orb.QuotaRefused as error:
            _record_orb_quota_cooldown(error, settings, request=request, repo=repo)
            return None
        except orb.OrbError as error:
            if managed and isinstance(error, orb.RateLimited):
                return 1, f"rate limit exceeded | {orb.format_launch_errors(failures, 173)}" if failures else "rate limit exceeded"
            if getattr(error, "reserved_by_other", False) or not isinstance(error, orb.LaunchRefused):
                failures.append((cand_model, str(error)))
                return 1, orb.format_launch_errors(failures)
            failures.append((cand_model, str(error)))
    return 1, orb.format_launch_errors(failures)


def call(tool, args, project=None, cwd=None, list_name=None):
    if tool == "t3_thread_read" and is_amp_thread(str(args.get("threadId", ""))):
        return read_thread(args["threadId"], str(args.get("head") or ""))
    if tool == "t3_thread_interrupt" and orb.is_runner_job(job := args.get("threadId")):
        if args.get("runId") is not None or ("runId" not in args and args.get("stop") is not True):
            return 1, "runner requires an explicit whole-job stop"
        try:
            return stop_runner_job(job)
        except (orb.OrbError, OSError, AttributeError, KeyError, TypeError) as error:
            return 1, f"runner stop failed ({type(error).__name__})"
    if not on():
        return None
    if tool == "t3_thread_organize" and args.get("action") == "settle" and is_amp_thread(str(args.get("threadId", ""))):
        return {}
    if tool != "t3_thread_launch" or args.get("scratch") is True:
        return None
    project = project or {}
    if not project.get("id") and args.get("projectId"):
        project = {**project, "id": args["projectId"]}
    repo = (project.get("repositoryIdentity") or {}).get("displayName")
    values = [project.get(key) for key in ("id", "title", "workspaceRoot")] + [repo]
    settings = _placement_settings()
    ios_repo, ios = _ios_project(project, settings)
    if not ios_repo and project.get("id") != "mac-ops" and not any(values[1:]):
        return 1, "orb dispatch cannot resolve the project identity; local start refused"
    if not ios_repo and any(str(value).lower().split("/")[-1] in {name.lower() for name in LOCAL - {"mac-ops"}} for value in values if value):
        place(project, None, None)
        return None
    request = args.get("clientRequestId")
    job = "runner:" + sha256(request.encode("utf-8", "surrogatepass")).hexdigest() if isinstance(request, str) and request.strip() else None
    pending_receipt = (1, "dispatch step timed out awaiting the M1 launch receipt")
    known, reclaim = None, False
    try:
        known = registry(strict=True)[1].get(job) if job else None
        if known is not None:
            if not isinstance(known, dict) or known.get("projectId") != args.get("projectId"):
                return 1, "runner request belongs to another project"
            if known.get("state") == "local":
                return None
            if known.get("state") != "retryable":
                return orb.amp_launch_reply(job, provider_thread(job, known), args.get("projectId"))
    except orb.OrbError as error:
        if ios_repo and known and known.get("state") == "starting":
            return pending_receipt
        try: ok = orb.launch_recovery_on() and not ios_repo and _can_reclaim(known, job) and not _is_in_flight(job) and str(error) == "runner job has no registered thread"
        except orb.OrbError as reg_err: return 1, str(reg_err)
        if not ok: return 1, str(error)
        reclaim = True
    if ios_repo:
        repo = ios_repo
        if place(project, None, None, settings=settings) is None:
            import journal

            reason = "launch_settings_unreadable" if ios is None else "ios_runner_unavailable"
            journal.emit("refused", "orb_bridge", repo=repo, reason=reason)
            return 1, "cannot read repository launch settings" if ios is None else "iOS job requires the M1 runner"
    elif not eligible(project):
        if not reclaim:
            return None
        try: return start_runner_job(job, request, args, None, None, repo, {}, reclaim_unregistered=True, local_if_absent=True)
        except orb.OrbError as error: return 1, str(error)
    root = os.path.expanduser((project or {}).get("workspaceRoot") or cwd or "")
    if not root:
        return 1, "the orb project has no workspace root"
    gate = str(args.get("title", "")).lower().startswith(("gate:", "prereview:"))
    sel = args.get("modelSelection") if isinstance(args.get("modelSelection"), dict) else {}
    model, err = amp_model(args.get("modelSelection"), gate=gate, explicit="modelSelection" in args, list_name=list_name or ("fix" if args.get("taskType") == "fix" else "build"))
    if err: return 1, err
    project_id = project.get("id") or args.get("projectId")
    if not repo and project_id:
        try:
            rows = orb.read_settings()["repos"]
            repo = next((name for name, row in rows.items()
                         if isinstance(row, dict) and row.get("projectId") == project_id), None)
            if repo is None and str(project_id).startswith("mcp:"):
                raise KeyError("project is missing from the ticket config")
        except (AttributeError, KeyError, OSError, RecursionError, TypeError, ValueError):
            import journal

            journal.emit("refused", "orb_bridge", reason="launch_settings_unreadable", projectId=project_id)
            return 1, "cannot read repository launch settings"
    managed = job if known is not None or (job and orb.live_runner(None) is not None) else None
    if not ios_repo and orb.launch_recovery_on():
        return _launch_with_fallback(managed, request, args, model, sel, root, repo, list_name, gate, reclaim, settings=settings)
    try:
        return start_runner_job(managed, request, args, model, root, repo, sel)
    except orb.OrbError as error:
        if ios_repo and managed and not isinstance(error, orb.LaunchRefused):
            if str(error) == "iOS dispatch needs the M1 runner and an absolute checkout path":
                remember(managed, args.get("projectId"), args.get("title"), "retryable")
                return 1, str(error)
            return pending_receipt
        return 1, "rate limit exceeded" if managed and isinstance(error, orb.RateLimited) else str(error)
