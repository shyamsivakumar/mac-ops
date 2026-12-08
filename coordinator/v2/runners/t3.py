"""T3 Code runner adapter wrapping the five t3_thread_* calls behind the v2 Runner port."""
from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import datetime, timezone
import json
import math
import os
import subprocess
from typing import Any

from coordinator.v2 import runner

DEFAULT_T3MCP = os.environ.get("COORDQ_T3MCP", "t3mcp")
CMD_TIMEOUT = 60
T3Fn = Callable[[str, Mapping[str, Any]], tuple[int, str]]


def _iso_ts(val: Any) -> float | None:
    if isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(float(val)):
        return float(val)
    if not isinstance(val, str) or not val.strip():
        return None
    for fmt in ("%Y-%m-%dT%H:%M:%S.%fZ", "%Y-%m-%dT%H:%M:%SZ"):
        try:
            return datetime.strptime(val.strip(), fmt).replace(tzinfo=timezone.utc).timestamp()
        except ValueError:
            continue
    return None


def _extract_thread_id(raw: str) -> str | None:
    try:
        obj = json.loads(raw) if raw else None
    except ValueError:
        return None
    if not isinstance(obj, Mapping):
        return None
    thr = obj.get("thread")
    for cand in (obj.get("threadId"), thr.get("threadId") if isinstance(thr, Mapping) else None, obj.get("id")):
        if (tid := runner.valid_session_id(cand)) is not None:
            return tid
    return None


def run_t3(tool: str, args: Mapping[str, Any], *, t3_bin: str = DEFAULT_T3MCP, timeout: int = CMD_TIMEOUT) -> tuple[int, str]:
    try:
        payload = json.dumps(dict(args), separators=(",", ":"))
        proc = subprocess.run([t3_bin, "call", tool, "-"], input=payload, capture_output=True, text=True, timeout=timeout, shell=False)
    except subprocess.TimeoutExpired:
        return 1, f"t3mcp {tool} timed out after {timeout}s"
    except (OSError, TypeError, ValueError) as exc:
        return 1, str(exc)
    return proc.returncode, (proc.stdout if proc.returncode == 0 else (proc.stderr or proc.stdout)).strip()


class T3Runner:
    """Adapter implementing coordinator.v2.runner.Runner over T3 Code MCP tools."""

    name: str = runner.DEFAULT_RUNNER

    def __init__(self, *, t3: T3Fn | None = None, t3_bin: str = DEFAULT_T3MCP, timeout: int = CMD_TIMEOUT) -> None:
        self._t3: T3Fn = t3 if t3 is not None else (lambda tool, args: run_t3(tool, args, t3_bin=t3_bin, timeout=timeout))

    def start(self, job: runner.Job) -> str:
        args: dict[str, Any] = {
            "title": job.title,
            "message": job.brief,
            "runtimeMode": job.runtime_mode,
            "clientRequestId": job.attempt,
        }
        if job.project_id:
            args["projectId"] = job.project_id
        if job.model_selection:
            args["modelSelection"] = dict(job.model_selection)
        if job.workspace_strategy:
            args["workspaceStrategy"] = dict(job.workspace_strategy)
        rc, out = self._t3("t3_thread_launch", args)
        if rc != 0:
            raise runner.RunnerError(out or f"exit {rc}", code="launch_failed", output=out)
        tid = _extract_thread_id(out)
        if tid is None:
            raise runner.RunnerError("missing threadId in t3_thread_launch response", code="missing_thread_id_in_launch_response", output=out)
        return tid

    def send(self, session_id: str, text: str, *, request_id: str | None = None) -> str:
        tid = runner.valid_session_id(session_id)
        if not tid:
            raise runner.RunnerError("invalid thread id", code="invalid_session_id")
        args: dict[str, Any] = {"threadId": tid, "message": text}
        if request_id:
            args["clientRequestId"] = request_id
        rc, out = self._t3("t3_thread_send", args)
        if rc != 0:
            raise runner.RunnerError(out or f"exit {rc}", code="send_failed", output=out)
        return out

    def stop(self, session_id: str) -> str:
        tid = runner.valid_session_id(session_id)
        if not tid:
            raise runner.RunnerError("invalid thread id", code="invalid_session_id")
        rc, out = self._t3("t3_thread_organize", {"threadId": tid, "action": "settle"})
        if rc != 0:
            raise runner.RunnerError(out or f"exit {rc}", code="stop_failed", output=out)
        return out

    def status(self, session_id: str) -> runner.SessionStatus:
        tid = runner.valid_session_id(session_id)
        if not tid:
            raise runner.RunnerError("invalid thread id", code="invalid_session_id")
        rc, out = self._t3("t3_thread_read", {"threadId": tid, "limit": 1})
        if rc != 0:
            raise runner.RunnerError(out or f"exit {rc}", code="status_failed", output=out)
        try:
            obj = json.loads(out) if out else {}
        except ValueError as exc:
            raise runner.RunnerError("t3_thread_read returned malformed JSON", code="status_failed", output=out) from exc
        th = obj.get("thread") if isinstance(obj, Mapping) and isinstance(obj.get("thread"), Mapping) else {}
        st = str(th.get("status") or "")
        active = bool(th.get("activeRunId")) or st in runner.LIVE_STATUSES
        return runner.SessionStatus(
            session_id=tid,
            status=st,
            active=active,
            settled=bool(th.get("settled")),
            title=str(th.get("title") or ""),
            project_id=th.get("projectId") if isinstance(th.get("projectId"), str) else None,
            updated_at=_iso_ts(th.get("updatedAt")),
            runner=self.name,
        )

    def list(self) -> dict[str, runner.SessionStatus]:
        unsettled: dict[str, runner.SessionStatus] = {}
        cursor: Any = None
        for _ in range(10):
            trc, tout = self._t3("t3_thread_list", {"allProjects": True, "settled": False, "limit": 200, **({"cursor": cursor} if cursor is not None else {})})
            if trc != 0:
                raise runner.RunnerError(f"t3 current state read failed: {tout[:200] or f'exit {trc}'}", code="list_failed", output=tout)
            try:
                td = json.loads(tout)
            except ValueError as exc:
                raise runner.RunnerError("t3 current state returned malformed JSON", code="list_failed", output=tout) from exc
            if not isinstance(td, Mapping) or not isinstance(td.get("threads"), list):
                raise runner.RunnerError("t3 current state missing threads list", code="list_failed", output=tout)
            for thr in td["threads"]:
                if (
                    not isinstance(thr, Mapping)
                    or not (tid := runner.valid_session_id(thr.get("threadId")))
                    or not isinstance(thr.get("settled"), bool)
                    or not isinstance(thr.get("status"), str)
                    or not thr["status"]
                ):
                    raise runner.RunnerError("t3 current state malformed thread row", code="list_failed", output=tout)
                if not thr["settled"]:
                    unsettled[tid] = runner.SessionStatus(
                        session_id=tid,
                        status=thr["status"],
                        active=thr["status"] in runner.LIVE_STATUSES,
                        settled=False,
                        title=str(thr.get("title") or ""),
                        project_id=thr.get("projectId") if isinstance(thr.get("projectId"), str) else None,
                        updated_at=_iso_ts(thr.get("updatedAt")),
                        runner=self.name,
                    )
            if (cursor := td.get("nextCursor")) is None:
                break
        else:
            raise runner.RunnerError("t3 current state truncated (>10 pages)", code="list_failed")
        return unsettled
