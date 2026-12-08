"""Pure Runner port contract, models.json runner lookup, and job_ended events (Harness v2)."""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
import re
from types import MappingProxyType
from typing import Any, Protocol, runtime_checkable

DEFAULT_RUNNER = "t3"
OUTCOMES: frozenset[str] = frozenset({"finished", "failed", "stopped", "refused", "max_tokens"})
LIVE_STATUSES: frozenset[str] = frozenset({"running", "starting", "queued", "preparing", "waiting"})
SESSION_ID_RE = re.compile(r"^[A-Za-z0-9_.:%-]{1,256}$")
_MODEL_LISTS: tuple[str, ...] = ("build", "fix", "review", "panel")
_REVIEW_KINDS: frozenset[str] = frozenset({"gate", "review", "prereview", "vote"})
_FIX_KINDS: frozenset[str] = frozenset({"fix", "check", "prereview-fix"})
_SEND_TOOLS: frozenset[str] = frozenset({"t3_thread_send", "send"})


def valid_session_id(value: Any) -> str | None:
    return value if isinstance(value, str) and not value.startswith("-") and SESSION_ID_RE.fullmatch(value) else None


class RunnerError(RuntimeError):
    """Error raised by a runner adapter when start, send, stop, status, or list fails."""

    def __init__(self, message: str, *, code: str = "adapter_error", output: str | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.output = message if output is None else output


@dataclass(frozen=True)
class Job:
    attempt: str
    kind: str
    title: str
    brief: str
    runner: str = DEFAULT_RUNNER
    repo: str | None = None
    ticket: int | None = None
    pr: int | None = None
    head: str | None = None
    project_id: str | None = None
    model_selection: Mapping[str, Any] | None = None
    workspace: str = "local"
    workspace_strategy: Mapping[str, Any] | None = None
    runtime_mode: str = "full-access"
    task_type: str | None = None
    extra: Mapping[str, Any] = MappingProxyType({})


@dataclass(frozen=True)
class SessionStatus:
    session_id: str
    status: str
    active: bool = False
    settled: bool = False
    title: str = ""
    project_id: str | None = None
    updated_at: float | None = None
    runner: str = DEFAULT_RUNNER
    outcome: str | None = None
    head: str | None = None
    final: str | None = None

    @property
    def is_live(self) -> bool:
        return self.active or self.status in LIVE_STATUSES


@dataclass(frozen=True)
class JobEnded:
    session: str | None
    outcome: str
    head: str | None = None
    final: str | None = None
    reason: str | None = None
    runner: str = DEFAULT_RUNNER
    attempt: str | None = None
    kind: str | None = None
    repo: str | None = None
    ticket: int | None = None
    pr: int | None = None
    model: str | None = None

    def to_event(self, *, ts: float | None = None, actor: str = "tick") -> dict[str, Any]:
        return job_ended_event(
            self.session, self.outcome, head=self.head, final=self.final, reason=self.reason,
            runner=self.runner, attempt=self.attempt, kind=self.kind, repo=self.repo,
            ticket=self.ticket, pr=self.pr, model=self.model, ts=ts, actor=actor,
        )


@runtime_checkable
class Runner(Protocol):
    name: str

    def start(self, job: Job) -> str: ...
    def send(self, session_id: str, text: str, *, request_id: str | None = None) -> Any: ...
    def stop(self, session_id: str) -> Any: ...
    def status(self, session_id: str) -> SessionStatus: ...
    def list(self) -> Mapping[str, SessionStatus]: ...


def job_ended_event(
    session: str | None,
    outcome: str,
    *,
    head: str | None = None,
    final: str | None = None,
    reason: str | None = None,
    runner: str = DEFAULT_RUNNER,
    attempt: str | None = None,
    kind: str | None = None,
    repo: str | None = None,
    ticket: int | None = None,
    pr: int | None = None,
    model: str | None = None,
    ts: float | None = None,
    actor: str = "tick",
) -> dict[str, Any]:
    eff_outcome = outcome if outcome in OUTCOMES else "failed"
    data: dict[str, Any] = {
        "session": session,
        "outcome": eff_outcome,
        "head": head,
        "final": final,
        "runner": runner or DEFAULT_RUNNER,
    }
    if reason:
        data["reason"] = reason
    row: dict[str, Any] = {
        "event": "job_ended",
        "actor": actor,
        "repo": repo,
        "ticket": ticket,
        "pr": pr,
        "head": head,
        "thread": valid_session_id(session),
        "attempt": attempt,
        "kind": kind,
        "model": model,
        "data": data,
    }
    if ts is not None:
        row["ts"] = ts
    return row


def normalize_job_ended(item: JobEnded | Mapping[str, Any], *, default_runner: str = DEFAULT_RUNNER, ts: float | None = None, actor: str = "tick") -> dict[str, Any]:
    if isinstance(item, JobEnded):
        return item.to_event(ts=ts, actor=actor)
    if not isinstance(item, Mapping):
        raise ValueError(f"unsupported job_ended item: {type(item).__name__}")
    raw_d = item.get("data")
    d: Mapping[str, Any] = raw_d if isinstance(raw_d, Mapping) else item
    sess = d.get("session") if isinstance(d.get("session"), str) else (item.get("thread") if isinstance(item.get("thread"), str) else None)
    r_name = d.get("runner") if isinstance(d.get("runner"), str) and d["runner"].strip() else default_runner
    return job_ended_event(
        sess,
        str(d.get("outcome") or "failed"),
        head=d.get("head") if isinstance(d.get("head"), str) else (item.get("head") if isinstance(item.get("head"), str) else None),
        final=d.get("final") if isinstance(d.get("final"), str) else None,
        reason=d.get("reason") if isinstance(d.get("reason"), str) else None,
        runner=r_name,
        attempt=item.get("attempt") if isinstance(item.get("attempt"), (str, int)) and not isinstance(item.get("attempt"), bool) else None,
        kind=item.get("kind") if isinstance(item.get("kind"), str) else None,
        repo=item.get("repo") if isinstance(item.get("repo"), str) else None,
        ticket=item.get("ticket") if isinstance(item.get("ticket"), int) and not isinstance(item.get("ticket"), bool) else None,
        pr=item.get("pr") if isinstance(item.get("pr"), int) and not isinstance(item.get("pr"), bool) else None,
        model=item.get("model") if isinstance(item.get("model"), str) else None,
        ts=item.get("ts") if isinstance(item.get("ts"), (int, float)) and not isinstance(item.get("ts"), bool) else ts,
        actor=str(item.get("actor") or actor),
    )


def runner_for_selection(
    models: Mapping[str, Any] | None,
    selection: Mapping[str, Any] | None,
    *,
    kind: str | None = None,
    task_type: str | None = None,
) -> str:
    if not isinstance(models, Mapping) or not isinstance(selection, Mapping):
        return DEFAULT_RUNNER
    inst, mod = selection.get("instanceId"), selection.get("model")
    if not isinstance(inst, str) or not isinstance(mod, str):
        return DEFAULT_RUNNER
    tt, rk = (task_type or "").lower(), (kind or "").lower()
    pref = "review" if (tt == "review" or rk in _REVIEW_KINDS) else ("fix" if (tt == "fix" or rk in _FIX_KINDS) else ("panel" if (tt == "panel" or rk == "panel") else "build"))
    order = (pref,) + tuple(ln for ln in _MODEL_LISTS if ln != pref)
    fallback: str | None = None
    for ln in order:
        entries = models.get(ln)
        if not isinstance(entries, (list, tuple)):
            continue
        for entry in entries:
            if not isinstance(entry, Mapping):
                continue
            esel = entry.get("selection")
            if not isinstance(esel, Mapping) or esel.get("instanceId") != inst or esel.get("model") != mod:
                continue
            raw_r = entry.get("runner")
            r_name = raw_r.strip() if isinstance(raw_r, str) and raw_r.strip() else DEFAULT_RUNNER
            if esel.get("options") == selection.get("options"):
                return r_name
            if fallback is None:
                fallback = r_name
    return fallback or DEFAULT_RUNNER


def is_send_request(req: Any) -> bool:
    return getattr(req, "tool", None) in _SEND_TOOLS


def job_from_request(req: Any, *, runner: str = DEFAULT_RUNNER, extra: Mapping[str, Any] = MappingProxyType({})) -> Job:
    return Job(
        attempt=req.attempt,
        kind=req.kind,
        title=req.title,
        brief=req.brief,
        runner=runner or DEFAULT_RUNNER,
        repo=req.repo,
        ticket=req.ticket,
        pr=req.pr,
        head=req.head,
        project_id=req.project_id,
        model_selection=MappingProxyType(dict(req.model_selection)) if isinstance(req.model_selection, Mapping) else None,
        workspace=req.workspace,
        workspace_strategy=MappingProxyType(dict(req.workspace_strategy)) if isinstance(req.workspace_strategy, Mapping) else None,
        runtime_mode=req.runtime_mode,
        task_type=req.task_type,
        extra=MappingProxyType(dict(extra)) if isinstance(extra, Mapping) else MappingProxyType({}),
    )
