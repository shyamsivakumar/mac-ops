import argparse
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from tests.test_gatekeep_backstop_reviewer import load_coordq

from tests.test_check_proof import BIN, load

supervisor = load(BIN / "supervisor.py", "dispatch_proof_supervisor")


MODEL = {"instanceId": "fixture", "model": "fixture"}
PROOF = Path(__file__).resolve()
FAKE_T3 = """
import json
import os
from pathlib import Path
import sys
import time

request = json.load(sys.stdin)["clientRequestId"]
with open("calls", "a") as handle:
    handle.write(request + "\\n")
accepted = Path("accepted-" + request)
first = not accepted.exists()
accepted.write_text("thread-" + request)
if request == "first" and first:
    Path("pid").write_text(str(os.getpid()))
    time.sleep(30)
print(json.dumps({"threadId": accepted.read_text()}))
"""


def configure(path):
    os.environ.update(COORDQ_DIR=str(path), COORD_JOURNAL_DIR=str(path / "journal"),
                      COORDQ_TICKETS_CONFIG=str(path / "tickets.json"), COORD_INBOX_HOOK="off",
                      ORB_DISPATCH="0")
    q = load_coordq()
    q.T3MCP = str(path / "fake-t3")
    q.T3MCP_TIMEOUT = 1
    q.kill_switch_on = lambda: False
    q.live = lambda: 0
    q.active_thread_ids = set
    q.cap = q.review_max = lambda: 10
    q.thread_status_or_none = lambda *_: None
    q.rebalance_launch_args = lambda args, *_, **__: args
    q.with_model = lambda args, **_: (args, None)
    q.wants_rules = lambda *_: False
    q.orb_project = lambda *_: {}
    q.stale_log_alarm = lambda: ""
    q.DECISIONS_PATH = str(path / "board.json")
    q.safe_refill = q.probe_one_block = lambda *_: None
    q.cmd_archive_failed = lambda *_, **__: None
    return q


def item(number, request):
    return {"id": number, "tool": "t3_thread_launch", "title": request, "priority": -number,
            "args": {"clientRequestId": request, "taskType": "standard", "modelSelection": MODEL}}


class DispatchPassBoundedTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name)
        environ = patch.dict(os.environ)
        environ.start()
        self.addCleanup(environ.stop)
        self.q = configure(self.path)
        receipt = patch.object(self.q.journal, "installation_receipt", return_value={})
        receipt.start()
        self.addCleanup(receipt.stop)
        fake = Path(self.q.T3MCP)
        fake.write_text(f"#!{sys.executable}\nimport os\nos.chdir({str(self.path)!r})\n" + FAKE_T3)
        fake.chmod(0o700)
        (self.path / "tickets.json").write_text('{}')
        (self.path / "board.json").write_text('{"items": []}')

    def dispatch(self):
        return self.q.cmd_dispatch(argparse.Namespace(dry_run=False))

    def rows(self, event):
        return [row for row in self.q.journal.recent_rows() if row["event"] == event]

    def test_timed_out_launch_defers_and_other_item_starts(self):
        self.q.save({"next": 3, "items": [item(1, "first"), item(2, "second")]})
        started = time.monotonic()
        self.assertIsNone(self.dispatch())
        self.assertLess(time.monotonic() - started, 10)
        pending, = self.q.load()["items"]
        self.assertEqual((pending["id"], pending.get("attempts", 0)), (1, 0))
        self.assertEqual([r["item"] for r in self.rows("launch_deferred")], [1])
        self.assertEqual([r["item"] for r in self.rows("launched")], [2])
        with self.assertRaises(ProcessLookupError):
            os.kill(int((self.path / "pid").read_text()), 0)

        with patch.dict(os.environ, ORB_DISPATCH="1"), patch.object(self.q.orb_bridge, "call") as orb:
            self.assertIsNone(self.dispatch())
            orb.assert_not_called()
        self.assertEqual(self.q.load()["items"], [])
        self.assertEqual((self.path / "calls").read_text().splitlines(), ["first", "second", "first"])
        self.assertEqual(sorted(p.name for p in self.path.glob("accepted-*")), ["accepted-first", "accepted-second"])
        self.assertEqual([r["item"] for r in self.rows("launched")], [2, 1])
        print("Child killed at its timeout. Item 2 started, then item 1 retried with the original request ID. Two accepted launches.")

    def test_pass_overrun_exits_and_fresh_supervisor_drains_queue(self):
        self.q.save({"next": 2, "items": [item(1, "waiting")]})
        command = [sys.executable, "-m", "evidence.MO-1789.dispatch_proof", str(self.path)]
        with self.q.Lock(True):
            stopped = subprocess.run([*command, "blocked"], capture_output=True, text=True, timeout=15)
        self.assertEqual(stopped.returncode, 124, stopped.stderr)
        self.assertEqual([i["id"] for i in self.q.load()["items"]], [1])
        row, = self.rows("dispatch_overrun")
        self.assertEqual(row["data"]["step"], "drain")
        self.assertGreaterEqual(row["data"]["seconds"], 0.4)
        fresh = subprocess.run([*command, "fresh"], capture_output=True, text=True, timeout=15)
        self.assertEqual(fresh.returncode, 0, fresh.stderr)
        self.assertEqual(self.q.load()["items"], [])
        self.assertEqual([r["item"] for r in self.rows("launched")], [1])
        print("A lock held through the awake limit produced dispatch_overrun for drain and exit 124. A fresh supervisor started the waiting item once.")

    def test_awake_pass_limit_kills_inflight_native_launch(self):
        self.q.save({"next": 2, "items": [item(1, "first")]})
        with patch.object(self.q, "DISPATCH_LIMIT", 1.5), patch.object(self.q, "T3MCP_TIMEOUT", 30):
            self.assertEqual(self.dispatch(), 124)
        self.assertEqual([i["id"] for i in self.q.load()["items"]], [1])
        self.assertEqual(self.rows("launched"), [])
        with self.assertRaises(ProcessLookupError):
            os.kill(int((self.path / "pid").read_text()), 0)

        self.assertIsNone(self.dispatch())
        self.assertEqual(self.q.load()["items"], [])
        self.assertEqual((self.path / "calls").read_text().splitlines(), ["first", "first"])
        self.assertEqual([r["item"] for r in self.rows("launched")], [1])
        print("The pass limit killed an in-flight launch. The next pass obtained the original receipt.")

    def test_refill_overrun_kills_the_ticket_process_group(self):
        self.q.save({"next": 1, "items": []})
        ticket = self.path / "fake-ticket"
        marker = self.path / "child.lock"
        ticket.write_text(
            f"#!{sys.executable}\n"
            "import fcntl, os, time\n"
            "child = os.fork()\n"
            "if child == 0:\n"
            f"    with open({str(marker)!r}, 'w') as handle:\n"
            "        fcntl.flock(handle, fcntl.LOCK_EX)\n"
            "        handle.write('ready')\n"
            "        handle.flush()\n"
            "        time.sleep(30)\n"
            "else:\n    os.waitpid(child, 0)\n"
        )
        ticket.chmod(0o700)
        self.q.TICKET_BIN = str(ticket)
        self.q.safe_refill = lambda _: self.q.ticket_start("fixture/repo", 7, False)
        with patch.object(self.q, "DISPATCH_LIMIT", 1.5):
            self.assertEqual(self.dispatch(), 124)
        self.assertEqual(marker.read_text(), "ready")
        verify_lock = "import fcntl, sys; f = open(sys.argv[1]); fcntl.flock(f, fcntl.LOCK_EX)"
        subprocess.run([sys.executable, "-c", verify_lock, str(marker)], check=True, timeout=3)
        self.assertEqual([r["data"]["step"] for r in self.rows("dispatch_overrun")], ["refill"])
        print("The refill overrun killed the ticket command and its child process.")

    def test_supervisor_names_the_recovery_step_on_overrun(self):
        self.q.save({"next": 1, "items": []})
        now = time.time()
        self.q.journal.emit("ticket_started", "fixture", repo="fixture/repo", ticket=7, attempt=1)
        with patch.object(self.q, "DISPATCH_LIMIT", 0.4), patch.object(
            supervisor, "_recover", side_effect=lambda *_: time.sleep(30)
        ), patch.object(supervisor, "read_since", return_value=(
            [{"event": "ticket_started", "repo": "fixture/repo", "ticket": 7, "attempt": 1, "ts": now}],
            False, {"files": {Path(self.q.journal.journal_path(now)).name: {}}}
        )):
            self.assertEqual(supervisor.dispatch(self.q), 124)
        self.assertEqual([r["data"]["step"] for r in self.rows("dispatch_overrun")], ["supervisor resend"])

    def test_recovery_reuses_proof_when_gate_row_is_pruned(self):
        key = "gate:fixture/repo#7:head"
        self.q.save({"next": 1, "items": [], "proofHeads": {key: {"state": "green", "tail": "OK"}}})
        with patch.object(self.q, "proof_state") as rerun:
            proof = self.q.proof_gate({"key": "MO"}, "fixture/repo", "7", {"scopeIssue": 7},
                                      key, False, set(), recovery=(key, 1))
        self.assertIn("OK", proof)
        rerun.assert_not_called()

    def test_early_alarm_rearms_until_awake_budget_expires(self):
        a = argparse.Namespace(dry_run=False)
        with patch.object(self.q.signal, "signal") as handler, patch.object(
            self.q.signal, "setitimer"
        ) as timer, patch.object(self.q.time, "monotonic", side_effect=[10, 11]), patch.object(
            self.q, "_dispatch_pass", side_effect=lambda *_: handler.call_args.args[1](None, None)
        ):
            self.q.cmd_dispatch(a)
        self.assertEqual([call.args[1] for call in timer.call_args_list], [600, 599, 0])
        self.assertEqual(self.rows("dispatch_overrun"), [])

    def test_uncertain_amp_submission_stays_queued(self):
        self.q.save({"next": 3, "items": [item(1, "amp"), item(2, "second")]})
        with patch.dict(os.environ, ORB_DISPATCH="1"), patch.object(
            self.q.orb_bridge, "call", side_effect=lambda _, args, *__:
            (1, "amp --executor timed out after 1s") if args["clientRequestId"] == "amp" else None
        ) as amp:
            self.dispatch()
            self.dispatch()
        self.assertEqual([c.args[1]["clientRequestId"] for c in amp.call_args_list], ["amp", "second"])
        self.assertEqual([i["id"] for i in self.q.load()["items"]], [1])
        self.assertEqual([r["item"] for r in self.rows("launched")], [2])

    def test_bad_queue_stops_before_starting_a_child(self):
        (self.path / "queue.json").write_text('{"next":')
        self.assertIsNone(self.dispatch())
        self.assertFalse((self.path / "calls").exists())
        self.assertTrue((self.path / "dispatch.stopped").exists())


if __name__ == "__main__":
    workdir, scenario = sys.argv[1:]
    q = configure(Path(workdir))
    q.DISPATCH_LIMIT = 0.4 if scenario == "blocked" else 5
    with patch.object(supervisor.runpy, "run_path", return_value=vars(q)), patch.object(
        q.journal, "installation_receipt", return_value={}
    ):
        sys.exit(supervisor.main(["--dispatch"]))
