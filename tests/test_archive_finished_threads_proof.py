import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "coordinator" / "overnight"))
import lane_driver as lane  # noqa: E402

BRIDGE = lane.orb_bridge
REPO = "shyamsivakumar/mac-ops"
HEAD = "a" * 40
VERDICT = f"CHECK: PASS {HEAD}\nVERDICT: PASS"


class ArchiveFinishedThreadsProof(unittest.TestCase):
    def setUp(self):
        scratch = self.enter(tempfile.TemporaryDirectory())
        self.enter(patch.dict("os.environ", {"COORDQ_DIR": scratch, "ORB_DISPATCH": "1", "AMP_BIN": "fixture-amp"}))
        self.enter(patch.object(lane, "CFG", {REPO: {}, "ascend/dbt": {"ascend": True}}))
        self.enter(patch.object(lane, "DRY", False))
        self.enter(patch.object(lane, "RECEIPTS", str(Path(scratch, "dispatch-receipts.json"))))
        self.receipts = {}
        self.ledger = {}
        self.exports = {}
        self.native = {}
        self.held = []
        self.archive_attempts = []
        self.settled = []
        self.refuse_archive = set()
        self.malformed_snapshot = False
        self.list_orbs = False
        self.journal = self.enter(patch.object(lane.journal, "emit", return_value={"written": True}))
        self.enter(patch.object(lane, "stall_receipts", return_value=self.receipts))
        self.enter(patch.object(lane, "t3", side_effect=self.t3))
        self.enter(patch.object(subprocess, "run", side_effect=self.amp))

    def enter(self, manager):
        result = manager.__enter__()
        self.addCleanup(manager.__exit__, None, None, None)
        return result

    def t3(self, tool, args):
        if tool == "t3_thread_list":
            rows = [row for row in self.native.values() if row["listed"] in args["statuses"]]
            cursor = args.get("cursor", 0)
            for row in rows:
                row.setdefault("updatedAt", "2026-01-01T00:00:00Z")
            page = {"threads": rows[cursor:cursor + 1], "nextCursor": cursor + 1 if cursor + 1 < len(rows) else None}
            return json.loads(BRIDGE.with_orbs(json.dumps(page), self.receipts, args)) if self.list_orbs else page
        thread = args["threadId"]
        if tool == "t3_thread_read":
            if BRIDGE.is_amp_thread(thread):
                return BRIDGE.call(tool, args)
            row = self.native[thread]
            items = [{"type": "assistant_message", "text": row["text"]}] if row.get("text") else []
            return {"thread": row, "items": items}
        if tool == "t3_thread_organize" and args["action"] == "settle":
            if BRIDGE.is_amp_thread(thread):
                return BRIDGE.call(tool, args)
            self.settled.append(thread)
            self.native[thread]["settled"] = True
            return {"sequence": 1}
        self.fail(tool)

    def amp(self, args, **kwargs):
        if args[1:] == ["top", "--stream-jsonl"]:
            initial = {"reconnecting": False, "threads": []}
            current = {"reconnecting": False, "threads": self.held} if not self.malformed_snapshot else {"threads": None}
            output = (json.dumps(initial) + "\n" + json.dumps(current) + "\n").encode()
            raise subprocess.TimeoutExpired(args, kwargs["timeout"], output=output)
        _, _, action, thread = args
        if action == "archive":
            self.archive_attempts.append(thread)
            return subprocess.CompletedProcess(args, 1 if thread in self.refuse_archive else 0, "", "")
        self.assertEqual(action, "export")
        blocks = [{"type": "text", "text": self.exports[thread]}] if self.exports[thread] else [{"type": "tool_use"}]
        return subprocess.CompletedProcess(args, 0, json.dumps({"messages": [{"role": "assistant", "content": blocks}]}), "")

    def orb(self, thread, role, number, report=None, state="completed", repo=REPO):
        key = f"{role}:{repo}#{number}:{HEAD}" if role != "ticket" else f"ticket:{repo}#{number}:a1"
        self.receipts[key] = thread
        BRIDGE.remember(thread, "p1", key, state)
        self.exports[thread] = report
        return key

    def t3_thread(self, thread, role, number, *, listed="completed", status="completed", text=None, **fields):
        self.receipts[f"{role}:{REPO}#{number}:{HEAD}"] = thread
        self.receipts[f"model:{thread}"] = {"instanceId": "codex", "model": "sol"}
        self.native[thread] = {"threadId": thread, "listed": listed, "status": status, "text": text, "title": thread, **fields}

    def test_archive_recorded_gate_and_settle_owned_t3_in_same_pass(self):
        self.orb("T-read", "gate", 1, VERDICT)
        self.orb("T-fix", "fix", 2, "pushed a fix")
        self.orb("T-check", "check", 3, "error: check failed", state="failed")
        self.orb("T-other", "gate", 4, VERDICT, repo="ascend/dbt")
        self.t3_thread("local-build", "ticket", 2, pullRequests=[{"number": 2}])
        self.t3_thread("local-review", "review", 5, listed="failed", status="failed")
        self.t3_thread("local-herdr", "check", 8, text="done", branch="herdr/owner")
        self.native["coordinator"] = {"threadId": "coordinator", "listed": "completed", "status": "completed",
                                      "title": "Coordinator", "updatedAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 1200))}
        lane.journal_verdict(REPO, 1, HEAD, "PASS", {"threadId": "T-read"}, self.ledger, report=VERDICT)
        lane.settle_idle_completed(self.ledger)
        lane.settle_idle_completed(self.ledger)
        self.assertCountEqual(self.archive_attempts, ["T-read", "T-fix", "T-check"])
        self.assertCountEqual(self.settled, ["local-build", "local-review"])
        events = [call.kwargs["thread"] for call in self.journal.call_args_list if call.args[0] == "thread_archived"]
        self.assertCountEqual(events, self.archive_attempts)
        self.assertEqual(self.journal.call_args_list[0].args[0], "gate_verdict")
        self.assertEqual(BRIDGE.read_thread("T-read", HEAD)["items"][0]["text"], VERDICT)

    def test_unread_gate_waits_one_pass_and_wrong_head_stays_unread(self):
        self.list_orbs = True
        self.orb("T-unread", "gate", 1, VERDICT, state="running")
        self.orb("T-bad", "gate", 2, VERDICT.replace(HEAD, "b" * 40))
        self.t3_thread("local-vote", "vote", 4, text=VERDICT, latestRunId="run-1")
        lane.settle_idle_completed(self.ledger)
        self.assertEqual((self.archive_attempts, self.settled), ([], []))
        self.assertEqual(BRIDGE.registry()[1]["T-unread"]["gateReport"], VERDICT)
        lane.settle_idle_completed(self.ledger)
        self.assertEqual((self.archive_attempts, self.settled), (["T-unread"], ["local-vote"]))

    def test_running_or_waiting_thread_is_rechecked(self):
        self.orb("T-running", "ticket", 3, state="running")
        self.orb("T-resumed", "review", 4, "prior result")
        self.held = [{"id": "T-resumed", "working": False, "executorConnected": True}]
        self.t3_thread("local-wait", "fix", 2, status="waiting", text="old report")
        self.t3_thread("local-no-result", "check", 6)
        lane.settle_idle_completed(self.ledger)
        self.assertEqual((self.archive_attempts, self.settled), ([], []))
        self.held.clear()
        self.native["local-wait"]["status"] = "completed"
        lane.settle_idle_completed(self.ledger)
        self.assertEqual((self.archive_attempts, self.settled), (["T-resumed"], ["local-wait"]))

    def test_partial_archive_failure_retries_only_failed_thread(self):
        self.orb("T-retry", "fix", 2, "done")
        self.orb("T-ok", "check", 3, "done")
        self.malformed_snapshot = True
        lane.settle_idle_completed(self.ledger)
        self.assertEqual(self.archive_attempts, [])
        self.malformed_snapshot = False
        self.refuse_archive.add("T-retry")
        lane.settle_idle_completed(self.ledger)
        self.refuse_archive.clear()
        lane.settle_idle_completed(self.ledger)
        self.assertCountEqual(self.archive_attempts, ["T-retry", "T-retry", "T-ok"])
        self.assertEqual(self.journal.call_count, 2)

    def test_dry_run_and_merge_cleanup_leave_amp_archive_to_pass(self):
        self.orb("T-gate", "gate", 2, VERDICT)
        with patch.object(lane, "DRY", True):
            lane.settle_idle_completed(self.ledger)
        lane.settle_ticket_threads(REPO, 2, 9, self.ledger)
        self.assertEqual(self.ledger, {})
        self.assertEqual(self.archive_attempts, [])
        self.journal.assert_not_called()
