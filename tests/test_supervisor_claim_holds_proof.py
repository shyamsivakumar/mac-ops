from datetime import datetime
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from tests import test_claims_board_proof as board_proof
from tests.test_gatekeep_backstop_reviewer import load_coordq
from tests.test_supervisor_events_proof import load_supervisor, row


REPO = "shyamsivakumar/mac-ops"


def at(clock):
    return datetime.fromisoformat(f"2026-12-02T{clock}+03:00").timestamp()


def request(number):
    return f"ticket:{REPO}#{number}:a1"


class SupervisorClaimHoldsProof(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.sup = load_supervisor()
        self.board = board_proof.claims
        self.clock = at("12:27:36")
        with_context = (
            patch.dict(os.environ, {"COORD_JOURNAL_DIR": str(self.root), "COORD_INBOX_HOOK": "off"}),
            patch.object(board_proof.journal.time, "time", side_effect=lambda: self.clock),
            patch.object(board_proof.journal, "installation_receipt", return_value={}),
        )
        for fixture in with_context:
            fixture.start()
            self.addCleanup(fixture.stop)
        self.journal = Path(board_proof.journal.journal_path(self.clock))
        self.queue = self.root / "queue.json"
        self.queue.write_text('{"items": []}')
        self.q = load_coordq()
        self.q.DIR = str(self.root)
        self.q.TICKETS_CONFIG = str(self.root / "tickets.json")
        Path(self.q.TICKETS_CONFIG).write_text(json.dumps({"repos": {REPO: {"key": "MO"}}}))
        self.status = {n: "completed" for n in (1489, 1501, 1507)}
        self.closed, self.prs, self.sent, self.logs = set(), [], [], []
        self.prs_error = None
        self.q.read_receipts = lambda: {request(n): n for n in self.status}
        self.q.thread_status_or_none = self.status.get
        self.q.cmd_start = lambda args, **_: self.sent.append((args.title, json.loads(args.args)["threadId"]))
        self.q.gh_json = self.github
        self.q.log = self.logs.append

    def github(self, url, **kwargs):
        if "/pulls?" in url:
            if self.prs_error:
                raise self.prs_error
            self.assertTrue(kwargs["fresh"])
            return self.prs
        number = int(url.rsplit("/", 1)[-1])
        return [{"state": "closed" if number in self.closed else "open", "labels": [{"name": "stage:started"}]}]

    def append(self, clock, event, **fields):
        with self.journal.open("a") as handle:
            handle.write(json.dumps(row(at(clock), event, **fields)) + "\n")

    def seed(self):
        for n in self.status:
            self.board.claim(f"{REPO}#{n}", [f"file-{n}.py"], request(n), 4 * 3600, None)
        self.append("12:27:38", "ticket_started", repo=REPO, ticket=1489, attempt=1, kind="build",
                    data={"taskType": "standard"})
        self.append("12:50:00", "attempt_started", attempt=request(1501), kind="build", data={"taskType": "standard"})
        self.append("12:50:41", "attempt_ended", attempt=request(1501))
        self.append("12:55:00", "gate_verdict", pr=1516)
        self.append("13:19:00", "attempt_ended", attempt=request(1489), data={"outcome": "completed"})

    def run_pass(self, clock):
        self.clock = at(clock)
        q = self.q
        pulls = {}
        return self.sup.pass_once(self.queue, lambda *args: self.sup._recover(q, pulls, *args),
                                  log=q.log, now=self.clock,
                                  handle_claims=lambda *args: self.sup._claim_pass(q, pulls, *args))

    def test_replay_releases_closed_claims_and_relaunches_idle_builder_once(self):
        self.assertTrue(callable(self.sup.claim_actions))
        self.seed()
        self.status[1489] = self.status[1507] = "running"
        self.closed.add(1501)
        self.assertEqual(self.run_pass("13:05:57"), [{"action": "release", "key": request(1501)}])
        self.status[1489] = "completed"
        self.assertEqual(self.run_pass("13:23:19"), [])
        self.assertEqual(self.run_pass("13:23:20"), [{"action": "release_relaunch", "key": request(1489)}])
        self.status[1507] = "completed"
        self.closed.add(1507)
        self.assertEqual(self.run_pass("13:24:25"), [{"action": "release", "key": request(1507)}])
        self.assertEqual(self.run_pass("13:35:59"), [])
        self.assertEqual(self.sent, [(f"relaunch {request(1489)}", 1489)])
        self.assertCountEqual(
            [(r["ticket"], r["data"]["reason"]) for r in self.board.audit() if r["data"]["action"] == "release"],
            [(1501, "release"), (1507, "release"), (1489, "release_relaunch")],
        )

    def test_open_pr_and_live_run_prevent_release_even_after_expiry(self):
        self.seed()
        self.prs = [{"number": 1517, "title": "Refs #1489, #1507", "body": None, "state": "open"}]
        self.closed.add(1507)
        self.status[1501] = "running"
        self.status[1489] = "completed"
        self.assertEqual(self.run_pass("16:28:00"), [])
        self.assertEqual({r["ticket"] for r in self.board.live()}, {1489, 1501, 1507})
        self.assertEqual(self.sent, [])
        with self.assertRaisesRegex(self.board.Refused, "file-1489.py held"):
            self.board.claim(f"{REPO}#9", ["file-1489.py"], "another-builder", 60, None, preview=True)
        self.status[1501] = "completed"
        self.closed.add(1501)
        self.assertEqual(self.run_pass("16:28:30"), [{"action": "release", "key": request(1501)}])

    def test_legacy_claim_survives_a_board_read_and_conflict_preview(self):
        claim = self.board.claim(f"{REPO}#1489", ["lane_driver.py"], request(1489), 1, None)
        self.clock = claim["data"]["expires_at"]
        with self.subTest(operation="preview"):
            with self.assertRaisesRegex(self.board.Refused, "lane_driver.py held"):
                self.board.claim(f"{REPO}#9", ["lane_driver.py"], "another-builder", 60, None, preview=True)
        with self.subTest(operation="live"):
            self.assertEqual(self.board.live(), [claim])

    def test_dispatch_preserves_pr_opened_during_liveness_read(self):
        self.seed()
        self.clock = at("13:36:00")
        self.closed.update(self.status)
        self.q.cmd_dispatch = lambda _, supervise: supervise()

        def becomes_open(thread):
            self.prs = [{"number": 1517, "title": "Refs #1489"}]
            return self.status[thread]

        self.q.thread_status_or_none = becomes_open
        self.sup.dispatch(self.q)
        self.assertEqual([r["ticket"] for r in self.board.live()], [1489])
        self.assertEqual(self.sent, [])

    def test_releasing_a_closed_claim_does_not_expire_another_lease(self):
        self.seed()
        self.board.claim(f"{REPO}#44", ["another.py"], "ordinary-fix", 1, None)
        self.closed.update(self.status)
        self.assertEqual(len(self.run_pass("13:35:00")), 3)
        actions = [json.loads(line) for line in self.journal.read_text().splitlines()]
        self.assertFalse(any(r.get("ticket") == 44 and r["data"].get("action") == "release" for r in actions))

    def test_read_failures_make_no_release(self):
        self.seed()
        self.closed.update(self.status)
        self.prs_error = RuntimeError("PR list unavailable")
        self.assertEqual(self.run_pass("13:35:00"), [])
        self.assertIn("PR list unavailable", self.logs[-1])
        self.prs_error = None
        self.prs = [{"number": 1517, "title": {"bad": "payload"}}]
        self.assertEqual(self.run_pass("13:35:01"), [])
        self.assertIn("open PR list unreadable", self.logs[-1])
        self.assertEqual(len(self.board.live()), 3)
        with self.journal.open("a") as handle:
            handle.write("{broken}\n")
        self.assertEqual(self.run_pass("13:35:02"), [])
        self.assertIn("journal missing or unreadable", self.logs[-1])
        self.assertNotIn('"action":"release"', self.journal.read_text())

    def test_failed_relaunch_leaves_claim_held_and_retries(self):
        self.seed()
        self.closed.update({1501, 1507})
        with patch.object(self.q, "cmd_start", side_effect=RuntimeError("queue write failed")):
            self.assertEqual(len(self.run_pass("13:34:01")), 2)
        self.assertEqual([r["ticket"] for r in self.board.live()], [1489])
        self.assertEqual(self.run_pass("13:34:02"), [{"action": "release_relaunch", "key": request(1489)}])

    def test_ticket_uses_same_learning_and_claim_survives_lease(self):
        self.seed()
        self.clock = at("13:19:01")
        ticket = board_proof.ticket
        issue = {"number": 1, "body": "In:\n- `own.py`\nOut: none", "type": "standard"}
        held = ticket.ticket_claim(REPO, issue, request(1))
        self.assertEqual(held["data"]["expires_at"] - self.clock, 259)
        self.clock += 260
        self.assertIn(held, self.board.live())

    def test_use_task_samples_when_sufficient_and_pool_sparse_types(self):
        rows = []
        for n in range(20):
            for task, gap, offset in (("standard", 4, 0), ("design", 60, 100)):
                ts = 300 * n + offset
                rid = request(ts + 1)
                rows.extend([row(ts, "attempt_started", attempt=rid, data={"taskType": task}),
                             row(ts + 5, "attempt_ended", attempt=rid),
                             row(ts + 5 + gap, "gate_verdict", pr=50)])
        self.assertEqual(self.board.learned_claim_limit(rows, "standard"), 4)
        self.assertEqual(self.board.learned_claim_limit(rows, "design"), 60)
        self.assertEqual(self.board.learned_claim_limit(rows, "other"), 60)
        self.assertIsNone(self.board.learned_claim_limit([], "standard"))
