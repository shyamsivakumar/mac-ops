import asyncio
from concurrent.futures import Future
import json
import os
import re
import subprocess
from threading import Lock
from uuid import uuid4

from . import tickets_config
from .runner import Runner

OUTCOMES = dict(completed="finished", failed="failed", interrupted="stopped",
                cancelled="stopped", rolled_back="stopped")
ACTIVE = {"idle", "preparing", "queued", "starting", "running", "waiting"}


class T3Runner(Runner):
    def __init__(self, project, model_selection, *, included_only=False):
        super().__init__()
        self._project, self._model, self._included_only = project, model_selection, included_only
        self._threads, self._pending = {}, {}
        self._lock = Lock()

    def _call(self, tool, **args):
        request = [os.environ.get("COORDQ_T3MCP", "t3mcp"), "call", f"t3_thread_{tool}", "-"]
        response = subprocess.run(request, input=json.dumps(args), capture_output=True, text=True, timeout=15, check=True)
        result = json.loads(response.stdout)
        if not isinstance(result, dict):
            raise ValueError(f"invalid runner {tool} response")
        return result

    def start(self, job_id, *, head, branch, prompt):
        self._require_shadow_journal()
        try:
            enabled = tickets_config.load().get("RUNNER_PORT") is True
        except (OSError, ValueError):
            enabled = False
        if not enabled or self._included_only is not True:
            raise ValueError("runner admission requires RUNNER_PORT and included subscription use")
        if (not all(isinstance(value, str) and value.strip() for value in (job_id, head, branch, prompt))
                or not re.fullmatch(r"[0-9a-f]{40}", head)):
            raise ValueError("a job key, immutable head, branch and prompt are required")
        with self._lock:
            if job_id not in self._threads:
                result = self._call("launch", projectId=self._project, title=job_id, message=prompt,
                                    clientRequestId=job_id, modelSelection=self._model,
                                    workspaceStrategy=dict(type="worktree", baseRef=head, branch=branch,
                                                           startFromOrigin=False))
                launched = result.get("thread", result)
                if not isinstance(thread := launched.get("threadId"), str) or not thread:
                    raise ValueError("launch did not return a thread")
                self._threads[job_id] = (thread, result.get("runId") or launched.get("latestRunId"))
                self.jobs[job_id] = (self, head, Future())
            elif self.jobs[job_id][1] != head:
                raise ValueError("job already has a different head")
        return job_id

    def send(self, job_id, prompt):
        if not isinstance(prompt, str) or not prompt.strip():
            raise ValueError("follow-up prompt is required")
        with self._lock:
            thread, prior_run = self._threads[job_id]
            pending = self._pending.get(job_id)
            if pending and pending[0] != prompt:
                raise ValueError("retry the unacknowledged follow-up first")
            if self.jobs[job_id][2].done():
                raise ValueError("a finished job requires a new job key")
            if not pending and not prior_run:
                state = self._call("read", threadId=thread, limit=1, maxCharsPerItem=1)["thread"]
                self._threads[job_id] = (thread, state["latestRunId"])
            self._pending[job_id] = pending or (prompt, uuid4().hex)
            reply = self._call("send", threadId=thread, message=prompt, mode="queue",
                               clientRequestId=self._pending[job_id][1])
            run = reply["runId"]
            if reply["delivery"] not in {"started", "queued"} or not isinstance(run, str) or not run:
                raise ValueError("send was not acknowledged")
            self._threads[job_id] = (thread, run)
            del self._pending[job_id]
        return True

    def stop(self, job_id):
        with self._lock:
            thread, _ = self._threads[job_id]
            self._call("interrupt", threadId=thread, stop=True)
            self._threads[job_id] = (thread, None)
            self._pending.pop(job_id, None)
        return True

    def _listed(self, thread):
        cursor = 0
        while True:
            page = self._call("list", projectId=self._project, statuses=list(OUTCOMES),
                              cursor=cursor, limit=100, includeSubagents=False)
            if any(row["threadId"] == thread for row in page["threads"]):
                return True
            next_cursor = page.get("nextCursor")
            if next_cursor is None:
                return False
            if type(next_cursor) is not int or next_cursor <= cursor:
                raise ValueError("runner list cursor did not advance")
            cursor = next_cursor

    def _final(self, thread, item):
        item_id, text, offset = item.get("itemId"), item["text"], 0
        while item.get("textTruncated"):
            next_offset = item["nextTextOffset"]
            if not item_id or type(next_offset) is not int or next_offset <= offset:
                raise ValueError("runner text offset did not advance")
            item, = self._call("read", threadId=thread, itemId=item_id, textOffset=next_offset,
                               maxCharsPerItem=20000)["items"]
            if item["itemId"] != item_id:
                raise ValueError("runner returned a different item")
            text, offset = text + item["text"], next_offset
        return text

    def _poll(self, job_id, list_first):
        with self._lock:
            thread, expected = self._threads[job_id]
            _, head, completion = self.jobs[job_id]
            if not completion.done():
                if list_first and not self._listed(thread):
                    return None
                reply = self._call("read", threadId=thread, view="messages", limit=100, runLimit=1,
                                   beforePosition=2**53 - 1, maxCharsPerItem=20000)
                state = reply["thread"]
                status, latest, pending = state["status"], state["latestRunId"], state["pendingRequestCount"]
                if (state["threadId"] != thread or status not in ACTIVE | OUTCOMES.keys()
                        or type(pending) is not int or pending < 0 or (status == "completed" and not latest)):
                    raise ValueError("invalid runner state")
                stale = latest == expected if job_id in self._pending else expected not in (None, latest)
                if status in ACTIVE or pending or state["activeRunId"] is not None or stale:
                    return None if list_first else dict(state="running", final=None, head=head, evidence={})
                item = next((row for row in reversed(reply["items"]) if latest and row.get("runId") == latest
                             and row.get("type") == "assistant_message" and isinstance(row.get("text"), str)), None)
                final = self._final(thread, item) if item else None
                completion.set_result((final, {"outcome": OUTCOMES[status], "final": final}))
            result = super().job_ended(job_id)
            if result is None:
                raise OSError("runner completion was not journaled")
            return {**result, "evidence": {"outcome": result["evidence"]["outcome"]}}

    async def read(self, job_id):
        return await asyncio.to_thread(self._poll, job_id, False)

    def job_ended(self, job_id):
        return self._poll(job_id, True)
