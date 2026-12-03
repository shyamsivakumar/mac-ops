import asyncio
import fcntl
import os
import re
from pathlib import Path

from . import journal


class Runner:
    def __init__(self):
        self.directory = Path(os.environ.get("COORD_JOURNAL_DIR") or journal.DEFAULT_DIR).expanduser().resolve()
        if self.directory == Path(journal.DEFAULT_DIR).expanduser().resolve() or not self.directory.is_dir():
            raise ValueError("an existing isolated shadow journal directory is required")
        self.jobs = {}

    def start(self, backend, *, repo, pr, head, prompt):
        if (not re.fullmatch(r"[\w-]+/[\w.-]+", repo, re.ASCII) or type(pr) is not int or pr < 1
                or not re.fullmatch(r"[0-9a-f]{40}", head) or not re.fullmatch(r"[a-z0-9-]+", backend.name)):
            raise ValueError("invalid shadow gate identity")
        job_id = f"gate:{repo}#{pr}:{head}:{backend.name}"
        if job_id not in self.jobs:
            task = asyncio.ensure_future(backend.run(head, prompt))
            self.jobs[job_id] = (backend, head, task)
            task.add_done_callback(lambda _: self.job_ended(job_id))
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
        result = self.job_ended(job_id)
        if result is None:
            raise OSError("shadow gate completion was not journaled")
        return result

    def job_ended(self, job_id):
        _, head, task = self.jobs[job_id]
        path = os.environ.get("COORD_JOURNAL_DIR")
        if not task.done() or not path or Path(path).resolve() != self.directory or os.environ.get("COORD_INBOX_HOOK") == "on":
            return None
        if task.cancelled():
            final, evidence = None, {"outcome": "stopped"}
        elif error := task.exception():
            final, evidence = None, {"outcome": "failed", "reason": type(error).__name__}
        else:
            final, evidence = task.result()
        result = dict(state="ended", final=final, head=head, evidence=evidence)
        try:
            with (self.directory / "shadow.lock").open("a") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                if any(isinstance(row, dict) and row.get("event") == "job_ended" and row.get("head") == head
                       and isinstance(data := row.get("data"), dict)
                       and (data.get("job_id"), data.get("outcome")) == (job_id, evidence["outcome"])
                       for row in journal.recent_rows()):
                    return result
                return result if journal.emit("job_ended", "shadow", job_id=job_id, head=head, **evidence) else None
        except OSError:
            return None
