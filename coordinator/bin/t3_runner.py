import asyncio
from concurrent.futures import Future
import json
import os
import re
import subprocess
from threading import Lock

from . import tickets_config
from .runner import Runner

OUTCOMES = {
    "completed": "finished",
    "failed": "failed",
    "cancelled": "stopped",
    "interrupted": "stopped",
    "rolled_back": "stopped",
}
ACTIVE = {"idle", "preparing", "queued", "starting", "running", "waiting"}


def _enabled():
    try:
        return tickets_config.load().get("RUNNER_PORT") is True
    except (OSError, ValueError):
        return False


class T3Runner(Runner):
    def __init__(self, project, model_selection, *, included_only=False):
        super().__init__()
        self._project, self._model = project, model_selection
        self._included_only = included_only
        self._threads = {}
        self._lock = Lock()

    def _call(self, tool, **args):
        request = [os.environ.get("COORDQ_T3MCP", "t3mcp"), "call", f"t3_thread_{tool}", "-"]
        response = subprocess.run(request, input=json.dumps(args), capture_output=True, text=True, timeout=15)
        if response.returncode:
            raise OSError(f"runner {tool} failed with exit {response.returncode}")
        result = json.loads(response.stdout)
        if not isinstance(result, dict):
            raise ValueError(f"invalid runner {tool} response")
        return result

    def start(self, job_id, *, head, branch, prompt):
        self._require_shadow_journal()
        if not _enabled() or self._included_only is not True:
            raise ValueError("runner admission requires RUNNER_PORT and included subscription use")
        if (not all(isinstance(value, str) and value.strip() for value in (job_id, head, branch, prompt))
                or not re.fullmatch(r"[0-9a-f]{40}", head)):
            raise ValueError("a job key, immutable head, branch and prompt are required")
        with self._lock:
            if job_id in self._threads:
                if self.jobs[job_id][1] != head:
                    raise ValueError("job already has a different head")
                return job_id
            result = self._call("launch", projectId=self._project, title=job_id, message=prompt,
                                clientRequestId=job_id, modelSelection=self._model,
                                workspaceStrategy={"type": "worktree", "baseRef": head, "branch": branch,
                                                   "startFromOrigin": False})
            thread = result.get("thread", result).get("threadId")
            if not isinstance(thread, str) or not thread:
                raise ValueError("launch did not return a thread")
            self._threads[job_id] = (thread, result.get("runId"))
            self.jobs[job_id] = (self, head, Future())
        return job_id

    def send(self, job_id, prompt):
        if not isinstance(prompt, str) or not prompt.strip():
            raise ValueError("follow-up prompt is required")
        with self._lock:
            thread, _ = self._threads[job_id]
            _, head, completion = self.jobs[job_id]
            if completion.done():
                self._record(job_id)
            reply = self._call("send", threadId=thread, message=prompt, mode="queue")
            run = reply["runId"]
            if reply["delivery"] not in {"started", "queued"} or not isinstance(run, str) or not run:
                raise ValueError("send was not acknowledged")
            self._threads[job_id] = (thread, run)
            self.jobs[job_id] = (self, head, Future())
        return True

    def stop(self, job_id):
        with self._lock:
            self._call("interrupt", threadId=self._threads[job_id][0], stop=True)
        return True

    def _snapshot(self, job_id):
        thread, expected_run = self._threads[job_id]
        _, head, completion = self.jobs[job_id]
        if not completion.done():
            reply = self._call("read", threadId=thread, view="messages", limit=100, runLimit=1,
                               beforePosition=2**53 - 1, maxCharsPerItem=20000)
            state = reply["thread"]
            status, latest = state["status"], state["latestRunId"]
            pending, active = state["pendingRequestCount"], state["activeRunId"]
            if (state["threadId"] != thread or status not in ACTIVE | OUTCOMES.keys()
                    or type(pending) is not int or pending < 0 or (active is not None and not isinstance(active, str))):
                raise ValueError("invalid runner state")
            if status in ACTIVE or pending or active or (expected_run and latest != expected_run):
                return dict(state="running", final=None, head=head, evidence={})
            if (status == "completed" and not isinstance(latest, str)) or not isinstance(reply["items"], list):
                raise ValueError("incomplete runner completion")
            final = next((item["text"] for item in reversed(reply["items"])
                          if latest and item.get("type") == "assistant_message" and item.get("runId") == latest
                          and isinstance(item.get("text"), str)), None)
            completion.set_result((final, {"outcome": OUTCOMES[status], "final": final}))
        return self._record(job_id)

    def _record(self, job_id):
        result = super().job_ended(job_id)
        if result is None:
            raise OSError("runner completion was not journaled")
        return {**result, "evidence": {"outcome": result["evidence"]["outcome"]}}

    def _read(self, job_id):
        with self._lock:
            return self._snapshot(job_id)

    async def read(self, job_id):
        return await asyncio.to_thread(self._read, job_id)

    def job_ended(self, job_id):
        with self._lock:
            thread, _ = self._threads[job_id]
            if self.jobs[job_id][2].done():
                return self._record(job_id)
            cursor = 0
            while True:
                page = self._call("list", projectId=self._project, statuses=list(OUTCOMES),
                                  cursor=cursor, limit=100, includeSubagents=False)
                rows = page["threads"]
                if not isinstance(rows, list):
                    raise ValueError("invalid runner list")
                if any(row["threadId"] == thread for row in rows):
                    result = self._snapshot(job_id)
                    return result if result["state"] == "ended" else None
                next_cursor = page.get("nextCursor")
                if next_cursor is None:
                    return None
                if type(next_cursor) is not int or next_cursor <= cursor:
                    raise ValueError("runner list cursor did not advance")
                cursor = next_cursor
