from contextlib import nullcontext
from copy import deepcopy
import json
import os
from pathlib import Path
import runpy
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from tests.test_supervisor_events_proof import NOW, load_supervisor, row

REPO = "shyamsivakumar/mac-ops"
PROJECT = "mo"
RUN = "run-6"
TASK = "bn49ikly6"
THREAD = {"threadId": "opus", "latestRunId": RUN, "status": "completed", "projectId": PROJECT,
          "providerInstanceId": "claudeAgent", "settled": False, "snoozed": False}
INACTIVE = {**THREAD, "activeRunId": None, "pendingRequestCount": 0, "archived": False}


def activity(position, kind, text, run=RUN):
    return {"position": position, "type": kind, "text": text, "runId": run,
            "visibility": "local", "status": "completed", "textTruncated": False}


def wait(*ids):
    return activity(37, "dynamic_tool", json.dumps({
        "toolName": "mcp__t3-code__t3_background_wait",
        "input": {"taskIds": ids},
        "output": {"structuredContent": {"matched": ids, "unmatched": []}},
    }))


OPUS_ACTIVITY = [
    activity(34, "notification", 'Command "Wait 25 seconds (run 5)" finished'),
    activity(36, "command_execution", f"$ sleep 25\nCommand running in background with ID: {TASK}. Output is being written to: /tmp/task.output"),
    wait(TASK),
    activity(38, "assistant_message", "Run 6 is in progress."),
]


class BackgroundWakeResendProof(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.sup = load_supervisor()
        self.queue = {"items": []}
        self.queue_path = self.root / "queue.json"
        self.queue_path.write_text(json.dumps(self.queue))
        config = self.root / "tickets.json"
        config.write_text(json.dumps({"repos": {REPO: {"projectId": PROJECT},
                                               "digitized/other": {"projectId": "ascend"}}}))
        for fixture in (
            patch.dict(os.environ, {"COORD_JOURNAL_DIR": str(self.root), "COORD_INBOX_HOOK": "off"}),
            patch.object(self.sup.journal.time, "time", return_value=NOW),
            patch.object(self.sup.journal, "installation_receipt", return_value={}),
        ):
            fixture.start()
            self.addCleanup(fixture.stop)
        self.journal = Path(self.sup.journal.journal_path(NOW))
        self.journal.write_text(json.dumps(row(NOW - 600, "started")) + "\n")
        self.logs = []
        self.sent = []
        self.canceled = []
        self.delivery = "started"
        self.stopped = False
        self.candidates = [deepcopy(THREAD)]
        self.report = {"thread": deepcopy(INACTIVE), "items": deepcopy(OPUS_ACTIVITY), "hasMore": False, "recentRuns": [
            {"runId": RUN, "status": "completed", "completedAt": "2026-12-15T11:58:00.000Z"}]}
        self.reports = {"opus": self.report}
        self.q = SimpleNamespace(
            TICKETS_CONFIG=config, Lock=lambda *_: nullcontext(True), path=lambda _: self.queue_path,
            load=lambda: self.queue, log=self.logs.append, t3_call=self.t3,
            cmd_dispatch=lambda _, supervise: supervise(), kill_switch_on=lambda: self.stopped,
            dispatch_stopped=lambda: False, live_holds=lambda _: [], merge_mode=self.merge_mode,
        )

    @staticmethod
    def merge_mode(repo, settings):
        return "ascend" if settings.get("ascend") or repo.startswith("digitized/") else "lane"

    def t3(self, tool, args, *, timeout):
        self.assertGreater(timeout, 0)
        self.assertLessEqual(timeout, 2)
        if tool == "t3_thread_list":
            return 0, json.dumps({"threads": self.candidates})
        if tool == "t3_thread_read":
            self.assertEqual(args["view"], "activity")
            self.assertEqual(args["beforePosition"], 2**53 - 1)
            report = self.reports[args["threadId"]]
            return (1, "inaccessible") if report is None else (0, json.dumps(report))
        if tool == "t3_thread_send":
            self.sent.append(args)
            return 0, json.dumps({"delivery": self.delivery, "runId": "continuation"})
        if tool == "t3_queue":
            self.canceled.append(args)
            return 0, "{}"
        self.fail(tool)

    def dispatch(self):
        self.sup.dispatch(self.q)

    def test_lost_wake_sends_once_across_dispatch_passes(self):
        self.dispatch()
        self.dispatch()
        self.assertEqual(len(self.sent), 1)
        send, = self.sent
        self.assertEqual(send["threadId"], "opus")
        self.assertIn(TASK, send["message"])
        self.assertIn("output file", send["message"])
        self.assertEqual(send["mode"], "queue")
        receipt, = [r for r in map(json.loads, self.journal.read_text().splitlines())
                    if r["event"] == "background_wake_resend"]
        self.assertEqual(receipt["data"]["key"], send["clientRequestId"])

    def test_reported_or_newer_run_gets_nothing(self):
        self.report["items"].append(activity(40, "notification", 'Command "Wait 25 seconds (run 6)" finished', None))
        self.dispatch()
        self.report["items"].pop()
        self.report["hasMore"] = True
        self.dispatch()
        self.report["hasMore"] = False
        self.report["thread"]["latestRunId"] = "run-7"
        self.dispatch()
        self.assertEqual(self.sent, [])

    def test_running_pending_and_stopped_get_nothing(self):
        for change in ({"status": "running", "activeRunId": "running"},
                       {"pendingRequestCount": 1}, {"settled": True}, {"snoozed": True}):
            self.report["thread"] = {**INACTIVE, **change}
            self.dispatch()
        self.report["thread"] = deepcopy(INACTIVE)
        self.report["recentRuns"][0]["completedAt"] = "2026-12-15T11:59:45.000Z"
        self.dispatch()
        self.report["recentRuns"][0]["completedAt"] = "2026-12-15T11:58:00.000Z"
        self.stopped = True
        self.dispatch()
        self.assertEqual(self.sent, [])

    def test_unreadable_and_malformed_threads_do_not_block_wait_only_thread(self):
        self.candidates = [{**THREAD, "threadId": thread} for thread in ("unreadable", "malformed", "opus")]
        self.reports.update(unreadable=None, malformed={
            **self.report, "thread": {**INACTIVE, "threadId": "malformed"}, "items": 4,
        })
        self.report["items"] = [wait(TASK, "another-task")]
        self.dispatch()
        self.assertEqual([s["threadId"] for s in self.sent], ["opus"])
        self.assertIn(f"{TASK}, another-task", self.sent[0]["message"])
        self.assertTrue(any("unreadable" in log for log in self.logs))
        self.assertTrue(any("malformed" in log for log in self.logs))

    def test_command_without_wait_and_ascend_exclusion(self):
        self.candidates.insert(0, {**THREAD, "threadId": "excluded", "projectId": "ascend"})
        self.report["items"] = [OPUS_ACTIVITY[1]]
        self.dispatch()
        self.assertEqual([s["threadId"] for s in self.sent], ["opus"])

    def test_concurrent_wake_cancels_queued_send(self):
        self.delivery = "queued"
        self.dispatch()
        self.dispatch()
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.canceled, [{"threadId": "opus", "action": "cancel", "queuedRunId": "continuation"}])

    def test_brief_prefix_tells_claude_agent_to_wait_in_foreground(self):
        prefix = runpy.run_path(str(Path(__file__).resolve().parents[1] / "coordinator/bin/ticket"))["brief_prefix"]
        self.assertIn("If you are running through claudeAgent, run commands whose results you need in the foreground.",
                      prefix({"repo": REPO, "builder": "opus"}))


if __name__ == "__main__":
    unittest.main()
