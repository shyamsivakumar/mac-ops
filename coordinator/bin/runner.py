import asyncio
from contextlib import closing
import fcntl
import json
import os
import re
import sqlite3
from pathlib import Path

from . import journal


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

    def start(self, backend, *, repo=None, pr=None, head, prompt, request_id=None):
        self._require_shadow_journal()
        enabled = journal.runner_port_enabled()
        name = getattr(backend, "name", None)
        if (not isinstance(head, str) or not re.fullmatch(r"[0-9a-f]{40}", head)
                or not isinstance(name, str) or not re.fullmatch(r"[a-z0-9-]+", name)):
            raise ValueError("invalid shadow gate identity")
        if request_id is None:
            if (not isinstance(repo, str) or not re.fullmatch(r"[\w-]+/[\w.-]+", repo, re.ASCII)
                    or type(pr) is not int or pr < 1):
                raise ValueError("invalid shadow gate identity")
            request_id = f"gate:{repo}#{pr}:{head}"
        else:
            if not enabled:
                raise ValueError("request identity requires RUNNER_PORT")
            key = journal.JOB_KEY.fullmatch(request_id) if isinstance(request_id, str) else None
            if (key is None or key["runner"] is not None or key["head"] not in (None, head)
                    or repo is not None or pr is not None):
                raise ValueError("invalid runner request identity")
        legacy_id, job_id = f"{request_id}:{name}", f"{request_id}:runner:{name}"
        if legacy_id in self.jobs or (not enabled and job_id not in self.jobs):
            job_id = legacy_id
        if job_id in self.jobs:
            if self.jobs[job_id][1] != head:
                raise ValueError("job already has a different head")
        else:
            task = asyncio.ensure_future(backend.run(head, prompt))
            self.jobs[job_id] = (backend, head, task)
            task.add_done_callback(lambda done: done.get_loop().run_in_executor(None, self.job_ended, job_id))
        return job_id

    def backend_of(self, job_id):
        job = self.jobs.get(job_id) if isinstance(job_id, str) else None
        return job[0] if job else None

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
