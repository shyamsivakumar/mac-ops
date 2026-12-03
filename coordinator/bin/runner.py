import asyncio
from contextlib import closing
import fcntl
import json
import os
import re
import sqlite3
from pathlib import Path

from . import journal


def _workspace_enabled():
    from . import tickets_config

    try:
        return tickets_config.load().get("RUNNER_PORT") is True
    except (OSError, ValueError, RecursionError):
        return False


class Runner:
    def __init__(self):
        self.directory = Path(os.environ.get("COORD_JOURNAL_DIR") or journal.DEFAULT_DIR).expanduser().resolve()
        self._require_shadow_journal()
        self.jobs = {}

    def _require_shadow_journal(self):
        configured = os.environ.get("COORD_JOURNAL_DIR")
        if (not configured or Path(configured).resolve() != self.directory or not self.directory.is_dir()
                or self.directory == Path(journal.DEFAULT_DIR).expanduser().resolve()
                or os.environ.get("COORD_INBOX_HOOK") == "on"):
            raise ValueError("an isolated shadow journal directory with inbox disabled is required")

    def start(self, backend, *, repo, pr, head, prompt, base_ref=None, branch=None):
        self._require_shadow_journal()
        if (not re.fullmatch(r"[\w-]+/[\w.-]+", repo, re.ASCII) or type(pr) is not int or pr < 1
                or not re.fullmatch(r"[0-9a-f]{40}", head) or not re.fullmatch(r"[a-z0-9-]+", backend.name)):
            raise ValueError("invalid shadow gate identity")
        job_id = f"gate:{repo}#{pr}:{head}:{backend.name}"
        workspace = (base_ref, branch)
        managed = workspace != (None, None) and _workspace_enabled()
        if job_id in self.jobs:
            admitted = getattr(self, "_workspace_specs", {}).get(job_id)
            conflict = admitted != workspace if admitted is not None else managed
            if conflict:
                raise ValueError("job already has a different workspace")
        else:
            if managed:
                if not all(isinstance(ref, str) and ref and not ref.startswith("-") and "\x00" not in ref
                           for ref in workspace):
                    raise ValueError("a base ref and branch are required")
                if not callable(getattr(backend, "run_workspace", None)):
                    raise ValueError("runner does not support managed workspaces")
                task = asyncio.ensure_future(backend.run_workspace(job_id, base_ref, branch, prompt))
                if not hasattr(self, "_workspace_specs"):
                    self._workspace_specs = {}
                self._workspace_specs[job_id] = workspace
            else:
                task = asyncio.ensure_future(backend.run(head, prompt))
            self.jobs[job_id] = (backend, None if managed else head, task)
            task.add_done_callback(lambda done: done.get_loop().run_in_executor(None, self.job_ended, job_id))
        return job_id

    def send(self, job_id, prompt):
        backend, _, task = self.jobs[job_id]
        if send := getattr(backend, "send", None):
            return send(task, prompt)
        raise NotImplementedError("this runner accepts one prompt")

    def stop(self, job_id):
        return self.jobs[job_id][2].cancel()

    async def read(self, job_id, wait=0):
        _, head, task = self.jobs[job_id]
        if wait and not task.done():
            await asyncio.wait([task], timeout=wait)
        if not task.done():
            return dict(state="running", final=None, head=head, evidence={})
        result = await asyncio.to_thread(self.job_ended, job_id)
        if result is None:
            raise OSError("shadow gate completion was not journaled")
        return result

    def _records(self):
        spool = self.directory.with_name(self.directory.name + ".spool")
        if spool.is_file():
            with closing(sqlite3.connect(f"{spool.as_uri()}?mode=ro", uri=True, timeout=2)) as db:
                for (line,) in db.execute("SELECT line FROM pending"):
                    yield json.loads(line)
        yield from journal.recent_rows()

    def job_ended(self, job_id):
        _, head, task = self.jobs[job_id]
        if not task.done():
            return None
        if task.cancelled():
            final, evidence = None, {"outcome": "stopped"}
        elif error := task.exception():
            final, evidence = None, {"outcome": "failed", "reason": type(error).__name__}
        elif head is None:
            try:
                final, evidence, head = task.result()
                if (not isinstance(evidence, dict) or not isinstance(evidence.get("outcome"), str)
                        or (head is not None and not re.fullmatch(r"[0-9a-f]{40}", head))
                        or (head is None and evidence["outcome"] == "completed")):
                    raise ValueError("invalid workspace completion")
            except (TypeError, ValueError):
                final, evidence, head = None, {"outcome": "failed", "reason": "invalid_workspace_completion"}, None
        else:
            final, evidence = task.result()
        result = dict(state="ended", final=final, head=head, evidence=evidence)
        try:
            self._require_shadow_journal()
            with (self.directory / "shadow.lock").open("a") as lock, closing(self._records()) as records:
                fcntl.flock(lock, fcntl.LOCK_EX)
                if any(isinstance(row, dict) and row.get("event") == "job_ended" and row.get("head") == head
                       and isinstance(data := row.get("data"), dict)
                       and (data.get("job_id"), data.get("outcome")) == (job_id, evidence["outcome"])
                       for row in records):
                    return result
                return result if journal.emit("job_ended", "shadow", job_id=job_id, head=head, **evidence) else None
        except (OSError, ValueError, sqlite3.Error):
            return None
