from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import sqlite3
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from tests.test_gatekeep_backstop_reviewer import load_coordq
from tests.test_background_wake_resend_proof import OPUS_ACTIVITY, activity, wait


REPO = "shyamsivakumar/mac-ops"
PROJECT = "lane"
BEFORE = "refs/t3/orchestration-v2/checkpoints/example/before"
AFTER = "refs/t3/orchestration-v2/checkpoints/example/after"
MOVED = "refs/t3/orchestration-v2/checkpoints/example/moved"
STATUS = "I couldn’t complete the issue in this turn. No PR was opened."
EARLY_END = "run_early_end"


class EarlyEndEventsProof(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.db_path = self.root / "t3.sqlite"
        self.repo = self.root / "repo"
        self.git("init", "-q", str(self.repo))
        self.git("commit", "-qm", "base", "--allow-empty", cwd=self.repo)
        base = self.git("rev-parse", "HEAD", cwd=self.repo)
        self.git("commit", "-qm", "new head", "--allow-empty", cwd=self.repo)
        for ref, parent in ((BEFORE, base), (AFTER, base), (MOVED, "HEAD")):
            commit = self.git("commit-tree", "HEAD^{tree}", "-p", parent, "-m", "checkpoint", cwd=self.repo)
            self.git("update-ref", ref, commit, cwd=self.repo)
        self.db = sqlite3.connect(self.db_path)
        self.addCleanup(self.db.close)
        self.db.executescript("""
            CREATE TABLE orchestration_events (
                sequence INTEGER PRIMARY KEY, stream_id TEXT, event_type TEXT, occurred_at TEXT, payload_json TEXT);
            CREATE TABLE orchestration_v2_projection_threads (
                thread_id TEXT PRIMARY KEY, project_id TEXT, payload_json TEXT, archived_at TEXT, deleted_at TEXT);
            CREATE TABLE orchestration_v2_projection_checkpoints (
                checkpoint_id TEXT PRIMARY KEY, scope_id TEXT, ordinal_within_scope INT, status TEXT, payload_json TEXT);
        """)
        self.config = self.root / "tickets.json"
        self.config.write_text(json.dumps({"repos": {REPO: {"projectId": PROJECT},
            "digitized/example": {"projectId": "ascend", "ascend": True}}}))
        self.queue = {"next": 1, "items": []}
        self.reports = {}
        self.sends = []
        self.cancels = []
        self.codes = {}
        self.logs = []
        self.delivery = "started"
        self.patch(patch.dict(os.environ, {"COORDQ_DIR": str(self.root), "T3_STATE_DB": str(self.db_path),
            "COORD_INBOX_HOOK": "off", "COORD_JOURNAL_DIR": str(self.root / "journal")}))
        self.q = load_coordq()
        self.q.TICKETS_CONFIG = self.config
        self.q.t3_call = self.call
        self.q.log = self.logs.append
        self.q.kill_switch_on = self.q.dispatch_stopped = lambda: False
        self.patch(patch.object(self.q.journal, "installation_receipt", return_value={}))
        self.q.save(self.queue)
        (self.root / "config.json").write_text('{"cap":20}')

    def patch(self, patcher):
        patcher.start()
        self.addCleanup(patcher.stop)

    @staticmethod
    def git(*args, cwd=None):
        return subprocess.check_output(["git", "-c", "user.name=Proof", "-c", "user.email=proof@example.invalid", *args],
                                       cwd=cwd, text=True, stderr=subprocess.DEVNULL).strip()

    def completion(self, thread, items, *, run=None, end="2026-12-02T22:35:19.185Z",
                   start="2026-12-02T22:34:49.121Z", after=AFTER, project=PROJECT, model="gpt-6.1-terra",
                   request=None, **current):
        run = run or thread + "-run"
        self.db.execute("INSERT OR IGNORE INTO orchestration_v2_projection_threads VALUES (?,?,?,NULL,NULL)",
                        (thread, project, json.dumps({"worktreePath": str(self.repo)})))
        for i, ref in enumerate((BEFORE, after)):
            self.db.execute("INSERT OR IGNORE INTO orchestration_v2_projection_checkpoints VALUES (?,?,?,?,?)",
                            (f"{run}:{i}", run, i, "ready", json.dumps({"ref": ref})))
        self.db.execute("INSERT INTO orchestration_events VALUES (NULL,?,'run.updated',?,?)",
                        (thread, end, json.dumps({"id": run, "status": "completed", "startedAt": start,
                          "completedAt": end, "modelSelection": {"model": model}, "checkpointId": f"{run}:1"})))
        self.db.commit()
        self.reports[thread] = {"thread": {"threadId": thread, "latestRunId": run, "status": "completed",
            "activeRunId": None, "pendingRequestCount": 0, "archived": False, "settled": False, "snoozed": False,
            "parentThreadId": None, "blockedOnThreadWait": False, "pendingBackgroundTasks": [], **current},
            "items": [{**row, "runId": run} for row in items]}
        if request:
            receipts = self.q.load_receipts() | {request: thread}
            Path(self.q.path("dispatch-receipts.json")).write_text(json.dumps(receipts))
        return run

    def call(self, tool, args, *, timeout):
        thread = args["threadId"]
        if tool == "t3_thread_read":
            self.assertEqual((args["view"], args["beforePosition"]), ("activity", 2**53 - 1))
            return self.codes.get(thread, 0), json.dumps(self.reports[thread])
        if tool == "t3_thread_send":
            self.assertEqual(args["mode"], "queue")
            self.sends.append((thread, args["clientRequestId"]))
            return 0, json.dumps({"delivery": self.delivery, "runId": "new-run"}) if self.delivery else "?"
        if tool == "t3_queue":
            self.cancels.append((thread, args["queuedRunId"]))
            return 0, "{}"
        self.fail(tool)

    def drain(self):
        from argparse import Namespace
        import supervisor

        with patch.object(self.q, "live", return_value=0), patch.object(self.q, "active_thread_ids", return_value=set()), \
                patch.object(self.q, "safe_refill"), patch.object(self.q, "probe_one_block"), \
                patch.object(self.q, "cmd_archive_failed"):
            self.q.cmd_dispatch(Namespace(dry_run=False, thread_ended=getattr(supervisor, "on_thread_ended", None)))

    def rows(self, event=EARLY_END):
        return [row for row in self.q.journal.recent_rows() if row["event"] == event]

    def test_historical_replay_and_shadow_proposals(self):
        self.drain()
        for thread, start, end in (
            ("parity-677", "22:34:49.121", "22:35:19.185"),
            ("parity-678", "22:34:51.628", "22:35:36.259"),
            ("parity-642", "22:34:37.184", "22:35:07.298"),
        ):
            self.completion(thread, [activity(17, "assistant_message", STATUS), activity(18, "checkpoint", None)],
                            start=f"2026-12-02T{start}Z", end=f"2026-12-02T{end}Z",
                            request=f"ticket:{REPO}#{thread.partition('-')[2]}:a1")
        for turn, start, end in (
            (4, "06:50:21.793", "06:50:26.734"),
            (5, "06:50:49.430", "06:50:54.819"),
            (6, "06:51:17.171", "06:51:22.243"),
        ):
            items = OPUS_ACTIVITY if turn != 6 else [*OPUS_ACTIVITY[:-1],
                                                      activity(38, "assistant_message", "Run 6 is now running.")]
            self.completion("opus", items, run=f"opus-run-{turn}", model="claude-opus-5-5",
                            start=f"2026-12-03T{start}Z", end=f"2026-12-03T{end}Z")
            self.drain()
        self.completion("lakshmiammal", [activity(45, "assistant_message", "## RCA findings\nThe report is complete."),
                                        activity(46, "checkpoint", None)], model="claude-opus-5-5",
                        start="2026-12-03T06:40:55.596Z", end="2026-12-03T06:43:41.010Z")
        self.completion("exp-sol", [activity(9, "assistant_message", "DONE")], model="gpt-6.2-sol",
                        start="2026-12-03T06:48:50.312Z", end="2026-12-03T06:51:32.122Z")
        self.drain()
        rows = self.rows()
        self.assertEqual([(r["kind"], r["model"], r["data"]["signature"]) for r in rows],
                         [("ticket", "gpt-6.1-terra", "status_line")] * 3
                         + [("direct", "claude-opus-5-5", "background_command_then_wait")] * 3)
        self.assertEqual(self.sends, [(r["thread"], "supervisor:early:" + r["data"]["run"]) for r in rows])
        queue = self.q.load()
        queue["t3EndSequence"] = 0
        self.q.save(queue)
        self.drain()
        self.assertEqual(len(self.rows()), 6)
        self.assertEqual(len(self.sends), 6)
        import gym
        switch = self.root / ".coordinator/gym.json"
        switch.parent.mkdir()
        switch.write_text('{"mode":"shadow"}')
        cache = self.root / "cache"
        cache.mkdir()
        with patch.object(gym.Path, "home", return_value=self.root), patch.object(gym.gh_gateway, "CACHE_DIR", cache):
            for expected in ("proposals=2 duplicates=0", "proposals=0 duplicates=2"):
                with redirect_stdout(io.StringIO()) as stdout:
                    gym.run("2026-12-03")
                self.assertIn(expected, stdout.getvalue())
        self.assertEqual(len(self.rows("gym_proposed")), 2)

    def test_busy_changed_head_and_unreadable(self):
        self.drain()
        pending = [activity(8, "assistant_message", STATUS)]
        self.completion("running", pending, activeRunId="new", status="running")
        self.completion("newer", pending, latestRunId="new")
        self.completion("committed", pending, after=MOVED)
        self.completion("three-minutes", pending, start="2026-12-02T22:32:19.185Z")
        self.completion("ascend", pending, project="ascend")
        self.completion("unreadable", pending)
        self.codes["unreadable"] = 1
        self.completion("malformed", pending)
        self.reports["malformed"]["items"] = {"nonsense": True}
        self.completion("background-pending", OPUS_ACTIVITY, pendingBackgroundTasks=[{"taskId": "native-wake"}])
        self.completion("fix", [wait("first", "second"), activity(38, "assistant_message", STATUS)], request=f"fix:{REPO}#86:" + "a" * 40)
        self.drain()
        self.assertEqual([(r["thread"], r["data"]["signature"]) for r in self.rows()],
                         [("running", "status_line"), ("unreadable", "unreadable"), ("malformed", "unreadable"),
                          ("background-pending", "background_command_then_wait"), ("fix", "wait_without_notification")])
        self.assertEqual(self.sends, [("fix", "supervisor:early:fix-run")])
        self.assertEqual(self.rows()[-1]["kind"], "fix")
        self.completion("error", [{**activity(5, "dynamic_tool", "Tool failed"), "status": "failed"}, *pending],
                        request=f"gate:{REPO}#86:" + "a" * 40)
        self.drain()
        self.assertEqual((self.rows()[-1]["kind"], self.rows()[-1]["data"]["signature"]), ("gate", "tool_error"))

    def test_mid_send_race_cancels_and_partial_send_is_not_retried(self):
        self.drain()
        self.completion("race", [activity(1, "assistant_message", STATUS)])
        self.delivery = "queued"
        self.drain()
        self.assertEqual(self.cancels, [("race", "new-run")])
        self.completion("uncertain", [activity(1, "assistant_message", STATUS)])
        self.delivery = None
        self.drain()
        q = self.q.load()
        q["t3EndSequence"] = 0
        self.q.save(q)
        self.drain()
        self.assertEqual(self.sends, [("race", "supervisor:early:race-run"), ("uncertain", "supervisor:early:uncertain-run")])
        self.assertIn("early end uncertain-run: continuation not confirmed", self.logs)

    def test_backstop_catch_is_written_for_recovery(self):
        import supervisor
        self.q.journal.emit("ticket_started", "ticket", repo=REPO, ticket=41, attempt=1, kind="build")
        first = supervisor.pass_once(self.q.path("queue.json"), lambda *_: "resend", log=self.logs.append)
        again = supervisor.pass_once(self.q.path("queue.json"), lambda *_: self.fail("duplicate resend"), log=self.logs.append)
        self.assertEqual((len(first), len(again)), (1, 0))
        self.assertEqual([row["data"]["action"] for row in self.rows("backstop_catch")], ["resend"])
        self.drain()
        self.completion("handled", [activity(1, "assistant_message", STATUS)], request=f"ticket:{REPO}#42:a1")
        self.q.journal.emit("ticket_started", "ticket", repo=REPO, ticket=42, attempt=1, kind="build")
        self.drain()
        self.assertEqual(self.sends, [("handled", "supervisor:early:handled-run")])
        supervisor.pass_once(self.q.path("queue.json"), lambda *_: self.fail("duplicate event resume"), log=self.logs.append)
        self.assertEqual(len(self.rows("backstop_catch")), 1)


if __name__ == "__main__":
    unittest.main()
