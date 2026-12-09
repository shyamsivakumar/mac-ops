#!/usr/bin/env python3
"""Launchd-owned ACP session supervisor: state tracking, session/load reattach, and journal emission."""
from __future__ import annotations
import argparse, contextlib, fcntl, json, os, signal, sys, tempfile, threading, time
from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path: sys.path.insert(0, str(_ROOT))
from coordinator.acp import acp, runner  # noqa: E402

JOURNAL_VERSION = 1
COMMON_FIELDS = ("repo", "ticket", "pr", "head", "thread", "item", "attempt", "kind", "model", "arm", "job")

def _pid_alive(pid: Any) -> bool:
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 1: return False
    try: os.kill(pid, 0); return True
    except OSError: return False

def _kill_pid(pid: Any) -> None:
    if not _pid_alive(pid) or pid == os.getpid(): return
    try: use_pg = os.getpgid(pid) == pid
    except OSError: use_pg = False
    for sig in (signal.SIGTERM, signal.SIGKILL):
        if not _pid_alive(pid): return
        with contextlib.suppress(OSError): os.killpg(pid, sig) if use_pg else os.kill(pid, sig)
        dl = time.monotonic() + 0.4
        while time.monotonic() < dl and _pid_alive(pid): time.sleep(0.02)

def _atomic_write_json(path: Path, payload: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh: json.dump(payload, fh, separators=(",", ":")); fh.flush(); os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError): os.unlink(tmp)
        raise

def _append_journal(base_path: Path, rows: Sequence[Mapping[str, Any]]) -> tuple[dict[str, Any], ...]:
    by_target, norm, now = {}, [], time.time()
    for raw_row in rows:
        row = {**{k: None for k in COMMON_FIELDS}, **runner.normalize_job_ended(raw_row, ts=now, actor="acp-supervisor"), "v": JOURNAL_VERSION}
        norm.append(row)
        target = base_path if base_path.suffix == ".jsonl" else base_path / f"events-{datetime.fromtimestamp(float(row['ts']), timezone.utc).strftime('%Y-%m')}.jsonl"
        by_target.setdefault(target, []).append((json.dumps(row, separators=(",", ":"), sort_keys=False) + "\n").encode("utf-8"))
    for target, chunks in by_target.items():
        target.parent.mkdir(parents=True, exist_ok=True); raw, written, fd = b"".join(chunks), 0, os.open(str(target), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o644)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX); view = memoryview(raw)
            while written < len(raw): written += os.write(fd, view[written:])
        finally:
            with contextlib.suppress(OSError): fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)
    return tuple(norm)

def _job_from_meta(sid: str, m: Mapping[str, Any]) -> runner.Job:
    rn, mod, cwd = str(m.get("runner") or "antigravity"), m.get("model"), m.get("cwd")
    tk, pr = (m.get(k) if isinstance(m.get(k), int) and not isinstance(m.get(k), bool) else None for k in ("ticket", "pr"))
    return runner.Job(attempt=str(m.get("attempt") or f"reattach:{sid}"), kind=str(m.get("kind") or "build"), title=str(m.get("title") or sid), brief="", runner=rn, repo=m.get("repo") if isinstance(m.get("repo"), str) else None, ticket=tk, pr=pr, head=m.get("head") if isinstance(m.get("head"), str) else None, model_selection={"instanceId": rn, "model": mod} if isinstance(mod, str) and mod else None, extra={"cwd": cwd} if isinstance(cwd, str) and cwd else {})

def _fail_event(sid: str, m: Mapping[str, Any], reason: str) -> dict[str, Any]:
    return runner.job_ended_event(sid, "failed", head=m.get("head"), reason=reason, runner=str(m.get("runner") or "antigravity"), attempt=m.get("attempt"), kind=m.get("kind"), repo=m.get("repo"), ticket=m.get("ticket"), pr=m.get("pr"), model=m.get("model"), actor="acp-supervisor")

class ACPSupervisor:
    """Supervises ACP child processes, tracks pids on disk, streams logs, and writes journal job_ended rows."""
    name = "acp-supervisor"

    def __init__(self, *, state_path: str | Path | None = None, state_dir: str | Path | None = None, log_dir: str | Path | None = None, journal_path: str | Path | None = None, registry: Mapping[str, Mapping[str, Any]] | None = None, config_path: str | Path | None = None, ssh_bin: str = "ssh", timeout: float = 30.0) -> None:
        base = Path(state_dir).expanduser() if state_dir is not None else Path.home() / ".local" / "state" / "coordinator"
        self.state_path = Path(state_path).expanduser() if state_path is not None else base / "acp-supervisor.json"
        self.log_dir = Path(log_dir).expanduser() if log_dir is not None else Path.home() / "Library" / "Logs" / "coordinator" / "sessions"
        self.journal_path = Path(journal_path).expanduser() if journal_path is not None else Path(os.environ.get("COORD_JOURNAL_DIR", "~/.local/state/coordinator/journal")).expanduser()
        self.runner = acp.ACPRunner("acp", registry=registry, config_path=config_path, log_dir=self.log_dir, ssh_bin=ssh_bin, timeout=timeout)
        self._lock, self._records = threading.Lock(), {}

    def _load_state(self) -> dict[str, dict[str, Any]]:
        if not self.state_path.is_file(): return {}
        try: raw = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError): return {}
        sess = raw.get("sessions") if isinstance(raw, Mapping) else None
        return {str(k): dict(v) for k, v in sess.items() if isinstance(k, str) and isinstance(v, Mapping)} if isinstance(sess, Mapping) else {}

    def _save_state(self) -> None: _atomic_write_json(self.state_path, {"version": 1, "supervisor_pid": os.getpid(), "updated_at": time.time(), "sessions": dict(self._records)})

    def _record_session(self, sid: str, job: runner.Job | None, meta: Mapping[str, Any] | None = None) -> None:
        s, m = self.runner._sessions.get(sid), meta or {}
        cwd = ((job.extra.get("cwd") or job.extra.get("workdir")) if job and isinstance(job.extra, Mapping) else None) or m.get("cwd")
        mod = (job.model_selection or {}).get("model") if job and isinstance(job.model_selection, Mapping) else m.get("model")
        self._records[sid] = {"session_id": sid, "runner": s.runner if s else (job.runner if job else str(m.get("runner") or "antigravity")), "pid": s.proc.pid if s else m.get("pid"), "cwd": cwd, "attempt": job.attempt if job else m.get("attempt"), "kind": job.kind if job else m.get("kind"), "repo": job.repo if job else m.get("repo"), "ticket": job.ticket if job else m.get("ticket"), "pr": job.pr if job else m.get("pr"), "head": job.head if job else m.get("head"), "model": mod, "title": job.title if job else m.get("title"), "started_at": m.get("started_at") or time.time()}

    def start(self, job: runner.Job) -> str:
        sid = self.runner.start(job)
        with self._lock: self._record_session(sid, job); self._save_state()
        return sid

    def send(self, session_id: str, text: str, *, request_id: str | None = None) -> str: return self.runner.send(session_id, text, request_id=request_id)
    def status(self, session_id: str) -> runner.SessionStatus: return self.runner.status(session_id)
    def list(self) -> dict[str, runner.SessionStatus]: return self.runner.list()

    def poll(self) -> tuple[dict[str, Any], ...]:
        if not (ended := self.runner.drain_ended()): return ()
        rows = _append_journal(self.journal_path, ended)
        with self._lock:
            for row in rows: self._records.pop((row.get("data") or {}).get("session") or row.get("thread") or "", None)
            self._save_state()
        return rows

    def reconcile(self) -> dict[str, list[str]]:
        saved, reattached, failed, fail_rows = self._load_state(), [], [], []
        for sid, meta in saved.items():
            if sid in self.runner._sessions and not self.runner._sessions[sid].settled: continue
            pid = meta.get("pid")
            if not runner.valid_session_id(sid) or not _pid_alive(pid): fail_rows.append(_fail_event(sid, meta, f"dead_session (pid {pid})")); failed.append(sid); continue
            try: self.runner.reattach(sid, runner_name=(str(meta["runner"]) if isinstance(meta.get("runner"), str) and meta["runner"] else None), cwd=meta.get("cwd"), prompt=meta.get("prompt"), job=_job_from_meta(sid, meta))
            except runner.RunnerError as exc: _kill_pid(pid); fail_rows.append(_fail_event(sid, meta, str(exc))); failed.append(sid); continue
            ns = self.runner._sessions.get(sid)
            if ns is not None and pid != ns.proc.pid: _kill_pid(pid)
            with self._lock: self._record_session(sid, None, meta)
            reattached.append(sid)
        if fail_rows: _append_journal(self.journal_path, fail_rows)
        if saved or self.state_path.exists():
            with self._lock: self._save_state()
        return {"reattached": reattached, "failed": failed}

    def stop(self, session_id: str | None = None) -> str:
        if session_id is not None: res = self.runner.stop(session_id); self.poll(); return res
        with self._lock: pids = {r.get("pid") for r in self._records.values()} | {s.proc.pid for s in self.runner._sessions.values()}
        self.runner.close()
        for pid in pids: _kill_pid(pid)
        self.poll()
        with self._lock:
            if self._records: self._records.clear(); self._save_state()
        return "stopped"

def main(argv: Sequence[str] | None = None) -> int:
    common = argparse.ArgumentParser(add_help=False)
    for flag, kw in (("--state-dir", {"default": argparse.SUPPRESS}), ("--log-dir", {"default": argparse.SUPPRESS}), ("--journal-dir", {"default": argparse.SUPPRESS}), ("--config", {"default": argparse.SUPPRESS}), ("--poll-interval", {"type": float, "default": argparse.SUPPRESS})): common.add_argument(flag, **kw)
    parser = argparse.ArgumentParser(description=__doc__, parents=[common]); sub = parser.add_subparsers(dest="cmd")
    for name in ("serve", "once", "status"): sub.add_parser(name, parents=[common])
    args = parser.parse_args(list(argv) if argv is not None else None); cmd = args.cmd or "once"
    sup = ACPSupervisor(state_dir=getattr(args, "state_dir", None), log_dir=getattr(args, "log_dir", None), journal_path=getattr(args, "journal_dir", None), config_path=getattr(args, "config", None))
    if cmd == "status": print(json.dumps({"state_path": str(sup.state_path), "sessions": sup._load_state()})); return 0
    if cmd == "once": rec, ended = sup.reconcile(), sup.poll(); print(json.dumps({"ok": True, "reconciled": rec, "ended": len(ended), "active": sorted(sup.list())})); return 0
    stop_ev = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT): signal.signal(sig, lambda *_: stop_ev.set())
    sup.reconcile(); interval = max(0.05, float(getattr(args, "poll_interval", 0.5)))
    try:
        while not stop_ev.is_set(): sup.poll(); stop_ev.wait(interval)
    finally: sup.stop()
    return 0

if __name__ == "__main__": raise SystemExit(main())
