"""ACP stdio JSON-RPC runner adapter implementing the v2 Runner port."""
from __future__ import annotations

from collections.abc import Mapping
import contextlib, json, os, queue, re, signal, subprocess, threading, time
from pathlib import Path
from typing import Any
from coordinator.acp import runner

DEFAULT_CONFIG_PATH = Path(__file__).resolve().parents[1] / "config" / "acp_runners.json"
_SENSITIVE_ENV_RE = re.compile(r"(?:API_KEY|TOKEN|SECRET|^ANTHROPIC_|^OPENAI_|^GEMINI_|^GOOGLE_API|^CODEX_API)", re.I)
_SAFE_HOST_RE, _SAFE_ARG_RE = re.compile(r"^[A-Za-z0-9._-]+$"), re.compile(r"^[A-Za-z0-9_./:@%+=,-]+$")
_REVIEW_KINDS, _OUTCOMES = frozenset({"gate", "review", "prereview", "vote"}), {"end_turn": "finished", "cancelled": "stopped", "canceled": "stopped", "max_tokens": "max_tokens", "refused": "refused"}
DEFAULT_REGISTRY: dict[str, dict[str, Any]] = {"antigravity": {"command": ["~/.local/opt/agy-acp/current/agy_acp_server.par"], "env": {"ANTIGRAVITY_HARNESS_PATH": "~/.local/opt/agy-acp/current/localharness_external"}, "mode": "yolo", "default_model": "gemini-4-neon-high"}, "claude": {"command": ["claude-agent-acp"], "mode": "bypassPermissions", "default_model": "opus"}, "cursor": {"command": ["cursor-agent", "--force", "acp"], "default_model": "gemini-4-neon"}, "codex": {"command": ["codex-acp"], "mode": "agent-full-access", "default_model": "gpt-6.2-sol[high]"}}

def _expand(v: str) -> str: return os.path.expanduser(v) if v == "~" or v.startswith("~/") else v
def _is_gate(job: runner.Job | None) -> bool: return job is not None and (((job.kind or "").lower() in _REVIEW_KINDS) or ((job.task_type or "").lower() == "review"))
def _is_ios(job: runner.Job | None) -> bool: return job is not None and ((job.task_type or "").lower() == "ios" or (isinstance(job.extra, Mapping) and job.extra.get("host") == "m1") or job.workspace == "m1")

def _load_registry(registry: Mapping[str, Mapping[str, Any]] | None, config_path: str | Path | None) -> dict[str, dict[str, Any]]:
    merged, cfg = {k: dict(v) for k, v in DEFAULT_REGISTRY.items()}, Path(config_path).expanduser() if config_path is not None else DEFAULT_CONFIG_PATH
    if config_path is not None or cfg.is_file():
        try: raw = json.loads(cfg.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc: raise runner.RunnerError(f"failed loading ACP runner config: {exc}", code="config_error") from exc
        entries = raw.get("runners") if isinstance(raw, Mapping) and isinstance(raw.get("runners"), Mapping) else raw
        if not isinstance(entries, Mapping): raise runner.RunnerError("invalid ACP runner config shape", code="config_error")
        merged.update({k: dict(v) for k, v in entries.items() if isinstance(k, str) and isinstance(v, Mapping)})
    return {**merged, **{str(k): dict(v) for k, v in registry.items()}} if registry is not None else merged

def _clean_env(spec: Mapping[str, Any], job: runner.Job | None) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not _SENSITIVE_ENV_RE.search(k) and k != "COORDINATOR_ROLE"}
    env.update({k: _expand(str(v)) for k, v in (spec.get("env") or {}).items() if isinstance(k, str) and not _SENSITIVE_ENV_RE.search(k)})
    return {**env, "COORDINATOR_ROLE": "gate"} if _is_gate(job) else env

def build_launch_command(spec: Mapping[str, Any], job: runner.Job | None, *, ssh_bin: str = "ssh") -> tuple[list[str], str | None]:
    raw, extra = spec.get("command"), (job.extra if job and isinstance(job.extra, Mapping) else {})
    argv = ([_expand(str(x)) for x in raw] if isinstance(raw, (list, tuple)) else ([_expand(str(raw))] if isinstance(raw, str) and raw.strip() else [])) + ([_expand(str(x)) for x in spec["args"]] if isinstance(spec.get("args"), (list, tuple)) else [])
    if not argv: raise runner.RunnerError("missing ACP runner command", code="launch_failed")
    if not _is_ios(job): raw_cwd = extra.get("cwd") or extra.get("workdir"); return argv, (raw_cwd if isinstance(raw_cwd, str) and raw_cwd and Path(raw_cwd).is_dir() else None)
    host = str(extra.get("host") or "m1")
    if host.startswith("-") or not _SAFE_HOST_RE.fullmatch(host): raise runner.RunnerError("invalid ssh host", code="invalid_args")
    renv = [f"{k}={_expand(str(v))}" for k, v in (spec.get("env") or {}).items() if isinstance(k, str) and not _SENSITIVE_ENV_RE.search(k)] + (["COORDINATOR_ROLE=gate"] if _is_gate(job) else [])
    if any(not _SAFE_ARG_RE.fullmatch(p) for p in (*argv, *(x.partition("=")[0] for x in renv), *(x.partition("=")[2] for x in renv))): raise runner.RunnerError("unsafe remote argument", code="invalid_args")
    return [ssh_bin, host, *(["env", *renv] if renv else ()), *argv], None

def _kill_proc(proc: subprocess.Popen[str]) -> None:
    for sig, wait_s in ((signal.SIGTERM, 0.5), (signal.SIGKILL, 1.0)):
        if proc.poll() is not None: return
        try: os.killpg(proc.pid, sig); proc.wait(timeout=wait_s); return
        except (OSError, subprocess.TimeoutExpired): continue

class _ACPSession:
    def __init__(self, sid: str, rname: str, proc: subprocess.Popen[str], log_path: Path, job: runner.Job | None, ended_out: list[dict[str, Any]], out_lock: threading.Lock) -> None:
        self.sid, self.runner, self.proc, self.log_path, self.job, self._ended_out, self._out_lock, self.status, self.active, self.settled, self.outcome, self.updated_at = sid, rname, proc, log_path, job, ended_out, out_lock, "running", True, False, None, time.time()
        self.chunks, self.pending, self.prompt_id, self.stop_req, self.ended, self._seq, self._lock, self._wlock, self._done, self.thread = [], {}, None, False, False, 0, threading.Lock(), threading.Lock(), threading.Event(), threading.Thread(target=self.reader_loop, daemon=True)
    def write(self, payload: Mapping[str, Any]) -> None:
        if self.proc.stdin is None or self.proc.poll() is not None: raise runner.RunnerError("ACP process stdin unavailable", code="send_failed")
        with self._wlock: self.proc.stdin.write(json.dumps(payload, separators=(",", ":")) + "\n"); self.proc.stdin.flush()
    def rpc(self, method: str, params: Mapping[str, Any], *, timeout: float = 30.0) -> dict[str, Any]:
        with self._lock: self._seq += 1; rid = self._seq; q: queue.Queue[dict[str, Any]] = queue.Queue(maxsize=1); self.pending[rid] = q
        try: self.write({"jsonrpc": "2.0", "id": rid, "method": method, "params": dict(params)}); msg = q.get(timeout=timeout)
        except (queue.Empty, OSError, BrokenPipeError) as exc: raise runner.RunnerError(f"ACP {method} failed: {exc}", code="rpc_failed") from exc
        finally:
            with self._lock: self.pending.pop(rid, None)
        if "error" in msg: raise runner.RunnerError(f"ACP {method} error: {msg['error']}", code="rpc_error")
        return dict(msg["result"]) if isinstance(msg.get("result"), Mapping) else {}
    def send_prompt(self, text: str) -> int:
        with self._lock: self._seq += 1; rid = self._seq; self.prompt_id = rid; self.chunks.clear(); self._done.clear(); self.status, self.active, self.settled, self.outcome, self.ended = "running", True, False, None, False
        self.write({"jsonrpc": "2.0", "id": rid, "method": "session/prompt", "params": {"sessionId": self.sid, "prompt": [{"type": "text", "text": text}]}}); return rid
    def finish(self, outcome: str, reason: str | None = None) -> None:
        with self._lock:
            if self.ended: return
            self.ended, self.settled, self.active, self.status, self.outcome, txt, j = True, True, False, outcome, outcome, "".join(self.chunks).strip() or None, self.job; self._done.set()
        with self._out_lock: self._ended_out.append(runner.job_ended_event(self.sid, outcome, head=j.head if j else None, final=txt, reason=reason, runner=self.runner, attempt=j.attempt if j else None, kind=j.kind if j else None, repo=j.repo if j else None, ticket=j.ticket if j else None, pr=j.pr if j else None, model=(j.model_selection or {}).get("model") if j and isinstance(j.model_selection, Mapping) else None))
    def _on_msg(self, msg: Mapping[str, Any]) -> None:
        method, mid, params = msg.get("method"), msg.get("id"), msg.get("params")
        if method == "session/update" and isinstance(params, Mapping):
            with self.log_path.open("a", encoding="utf-8") as fh: fh.write(json.dumps(params, separators=(",", ":")) + "\n")
            upd = params.get("update") if isinstance(params.get("update"), Mapping) else {}
            if upd.get("sessionUpdate") == "agent_message_chunk" and isinstance(upd.get("content"), Mapping) and isinstance(upd["content"].get("text"), str): self.chunks.append(upd["content"]["text"])
            self.updated_at = time.time(); return
        if isinstance(method, str) and mid is not None:
            opts = params.get("options", []) if isinstance(params, Mapping) else []
            pick = next((o for o in opts if isinstance(o, Mapping) and str(o.get("kind", "")).lower().startswith("allow")), opts[0] if opts else {})
            self.write({"jsonrpc": "2.0", "id": mid, **({"result": {"outcome": {"outcome": "selected", "optionId": (pick.get("optionId") if isinstance(pick, Mapping) else None) or "allow"}}} if "permission" in method else {"error": {"code": -32601, "message": "not supported"}})}); return
        if mid is None: return
        with self._lock: q, is_p = self.pending.get(mid), (mid == self.prompt_id)
        if q is not None: q.put(dict(msg))
        elif is_p: sr = str((msg.get("result") or {}).get("stopReason") or "") if isinstance(msg.get("result"), Mapping) else ""; self.finish("failed" if "error" in msg else _OUTCOMES.get(sr, "failed"), str(msg["error"]) if "error" in msg else (None if sr in _OUTCOMES else f"unexpected stopReason: {sr}"))
    def reader_loop(self) -> None:
        for line in self.proc.stdout or ():
            try: msg = json.loads(line); isinstance(msg, Mapping) and self._on_msg(msg)
            except ValueError: continue
            except (OSError, BrokenPipeError, runner.RunnerError): break
        try: rc = self.proc.poll() if self.proc.poll() is not None else self.proc.wait(timeout=2.0)
        except subprocess.TimeoutExpired: rc = None
        with contextlib.suppress(OSError): self.proc.stdin and self.proc.stdin.close()
        with contextlib.suppress(OSError): self.proc.stdout and self.proc.stdout.close()
        with self._lock: [q.put_nowait({"error": {"code": -1, "message": f"agent exited ({rc})"}}) for q in self.pending.values() if not q.full()]
        if not self.ended: self.finish("stopped" if self.stop_req else "failed", "cancelled" if self.stop_req else f"agent exited ({rc})")
    def to_status(self) -> runner.SessionStatus:
        with self._lock: return runner.SessionStatus(session_id=self.sid, status=self.status, active=self.active, settled=self.settled, title=self.job.title if self.job else "", project_id=self.job.project_id if self.job else None, updated_at=self.updated_at, runner=self.runner, outcome=self.outcome, head=self.job.head if self.job else None, final="".join(self.chunks).strip() or None)

class ACPRunner:
    """Adapter implementing coordinator.v2.runner.Runner over stdio ACP JSON-RPC."""

    def __init__(self, name: str = "acp", *, registry: Mapping[str, Mapping[str, Any]] | None = None, config_path: str | Path | None = None, log_dir: str | Path | None = None, ssh_bin: str = "ssh", timeout: float = 30.0) -> None:
        self.name, self._registry, self._ssh_bin, self._timeout, self._log_dir = name, _load_registry(registry, config_path), ssh_bin, timeout, (Path(log_dir).expanduser() if log_dir is not None else Path.home() / "Library" / "Logs" / "coordinator" / "sessions")
        self._sessions: dict[str, _ACPSession] = {}; self._ended: list[dict[str, Any]] = []; self._lock = threading.Lock()
    def _resolve(self, job: runner.Job | None, runner_name: str | None = None) -> tuple[str, Mapping[str, Any]]:
        hit = next((c for c in ([runner_name] + ([job.runner, job.extra.get("acp_runner") if isinstance(job.extra, Mapping) else None, (job.model_selection or {}).get("instanceId") if isinstance(job.model_selection, Mapping) else None] if job else []) + [self.name]) if isinstance(c, str) and c in self._registry), None)
        if hit is None and job is not None and job.runner not in ("t3", "acp", ""): raise runner.RunnerError(f"unknown ACP runner: {job.runner}", code="unknown_runner")
        key = hit or ("antigravity" if "antigravity" in self._registry else next(iter(self._registry))); return key, self._registry[key]
    def _get(self, session_id: str, code: str = "unknown_session") -> tuple[str, _ACPSession]:
        if not (sid := runner.valid_session_id(session_id)): raise runner.RunnerError("invalid session id", code="invalid_session_id")
        with self._lock: sess = self._sessions.get(sid)
        if sess is None: raise runner.RunnerError(f"unknown session: {sid}", code=code)
        return sid, sess
    def _open(self, job: runner.Job | None, *, runner_name: str | None = None, load_sid: str | None = None, cwd: str | None = None) -> _ACPSession:
        r_name, spec = self._resolve(job, runner_name); argv, local_cwd = build_launch_command(spec, job, ssh_bin=self._ssh_bin); work = cwd or ((job.extra.get("cwd") or job.extra.get("workdir")) if job and isinstance(job.extra, Mapping) else None) or local_cwd or os.getcwd(); self._log_dir.mkdir(parents=True, exist_ok=True)
        try: proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, env=_clean_env(spec, job), cwd=local_cwd, bufsize=1, shell=False, start_new_session=True)
        except OSError as exc: raise runner.RunnerError(f"failed spawning ACP runner {r_name}: {exc}", code="launch_failed") from exc
        sess = _ACPSession(load_sid or "pending", r_name, proc, self._log_dir / f"{load_sid or 'pending'}.log", job, self._ended, self._lock); sess.thread.start()
        try:
            init = sess.rpc("initialize", {"protocolVersion": 1, "clientCapabilities": {"fs": {"readTextFile": False, "writeTextFile": False}, "terminal": False}}, timeout=self._timeout)
            if load_sid is not None and not (isinstance(init.get("agentCapabilities"), Mapping) and init["agentCapabilities"].get("loadSession")): raise runner.RunnerError("agent does not support session/load", code="load_unsupported")
            res = sess.rpc("session/load" if load_sid else "session/new", {"cwd": work, "mcpServers": [], **({"sessionId": load_sid} if load_sid else {})}, timeout=self._timeout)
            if not (sid := runner.valid_session_id(res.get("sessionId") or load_sid)): raise runner.RunnerError("missing valid sessionId from ACP agent", code="missing_thread_id_in_launch_response")
            sess.sid, sess.log_path, want_mode, modes = sid, self._log_dir / f"{sid}.log", spec.get("mode"), (res.get("modes") if isinstance(res.get("modes"), Mapping) else {})
            if isinstance(want_mode, str) and want_mode and modes.get("currentModeId") != want_mode:
                try: sess.rpc("session/set_mode", {"sessionId": sid, "modeId": want_mode}, timeout=self._timeout)
                except runner.RunnerError as exc:
                    if "-32601" not in str(exc): raise
        except Exception: sess.ended = True; _kill_proc(proc); sess.thread.join(timeout=0.5); raise
        with self._lock: self._sessions[sess.sid] = sess
        return sess
    def start(self, job: runner.Job) -> str:
        sess = self._open(job, load_sid=runner.valid_session_id(job.extra.get("session_id")) if isinstance(job.extra, Mapping) else None); sess.send_prompt(job.brief); return sess.sid
    def reattach(self, session_id: str, *, runner_name: str | None = None, cwd: str | None = None, prompt: str | None = None, job: runner.Job | None = None) -> str:
        if not (sid := runner.valid_session_id(session_id)): raise runner.RunnerError("invalid session id", code="invalid_session_id")
        sess = self._open(job, runner_name=runner_name, load_sid=sid, cwd=cwd); sess.send_prompt(prompt) if prompt is not None else None; return sess.sid
    def send(self, session_id: str, text: str, *, request_id: str | None = None) -> str: return request_id or str(self._get(session_id)[1].send_prompt(text))
    def status(self, session_id: str) -> runner.SessionStatus: return self._get(session_id, "status_failed")[1].to_status()
    def list(self) -> dict[str, runner.SessionStatus]:
        with self._lock: return {sid: s.to_status() for sid, s in list(self._sessions.items()) if not s.settled}
    def drain_ended(self) -> tuple[dict[str, Any], ...]:
        with self._lock: out = tuple(self._ended); self._ended.clear(); return out
    def stop(self, session_id: str) -> str:
        sid, sess = self._get(session_id); sess.stop_req = True
        if sess.proc.poll() is None:
            try: sess.write({"jsonrpc": "2.0", "method": "session/cancel", "params": {"sessionId": sid}})
            except (OSError, BrokenPipeError, runner.RunnerError): pass
            sess._done.wait(timeout=0.5); _kill_proc(sess.proc); sess.thread.join(timeout=0.5)
        if not sess.ended: sess.finish("stopped", "cancelled")
        return "stopped"
    def close(self) -> None:
        with self._lock: items = list(self._sessions.items())
        for sid, sess in items: self.stop(sid) if sess.proc.poll() is None else sess.thread.join(timeout=0.5)
