import json
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

from tests import test_runner_ticket

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "coordinator/overnight"))
import lane_driver as lane

REPO = "shyamsivakumar/mac-ops"
HEAD = "a" * 40
PASS = f"CHECK: PASS {HEAD}\nPROVIDES: PASS {HEAD}\nVERDICT: PASS"


class LaneRunnerProof(unittest.TestCase):
    def test_flag_off_keeps_legacy_reads(self):
        self.exercise(False)

    def test_flag_on_uses_runner_and_keeps_job_ended_rows(self):
        self.exercise(True)

    def exercise(self, enabled):
        fixture = test_runner_ticket.RunnerTicketProof()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        fixture.config.write_text(json.dumps({"RUNNER_PORT": enabled}))
        jobs = {f"ticket:{REPO}#7:a1": "builder", f"ticket:{REPO}#7:a2": "retry"}
        receipts = {f"gate:{REPO}#8:{HEAD}": "gate", "base:gate": "main", **jobs}
        receipt_path = fixture.path / "dispatch-receipts.json"
        receipt_path.write_text(json.dumps(receipts))
        state = {"items": [], "launchAttempts": {
            key: {"thread": handle, "runnerJob": True, "logged": True, "fields": fixture.q.launch_fields(1, {}, key)}
            for key, handle in jobs.items()
        }}
        statuses = {"gate": "running", "builder": "completed", "retry": "failed"}
        ledger = {}
        failed_read = True

        def backend(_tool, query):
            job = query["threadId"]
            if job == "retry" and failed_read:
                return 0, "unreadable"
            offset = query.get("textOffset", 0)
            item = {"type": "assistant_message", "itemId": "reply", "text": PASS[offset:] if offset else PASS[:8],
                    "textTruncated": not offset, "nextTextOffset": 8}
            return 0, json.dumps({"thread": {"threadId": job, "status": statuses[job]}, "items": [item]})

        def run(command):
            if enabled:
                self.assertEqual(command[1:4], ["runner", "read", "job"])
                result = fixture.cli(command)
                result.check_returncode()
                return result.stdout
            self.assertEqual(command[1:3], ["call", "t3_thread_read"])
            return backend(command[2], json.loads(command[-1]))[1]

        with patch.object(fixture.q, "t3_call", backend), patch.multiple(
                lane, RECEIPTS=str(receipt_path), CFG={REPO: {"gateWritesTests": "on"}}, DRY=False,
                run=run, stall_receipts=lambda: receipts, settle_dead_run=Mock(return_value=True)):
            self.assertEqual(lane.gate_verdict(REPO, 8, HEAD, "main", ledger)[0], "running")
            statuses["gate"] = "completed"
            self.assertEqual(lane.gate_verdict(REPO, 8, HEAD, "main", ledger), ("PASS", {"threadId": "gate"}, PASS))
            lane.settle_ticket_threads(REPO, 8, 7, ledger)
            self.assertEqual(ledger, {"ticket-settled:builder": "settled", "ticket-settled:gate": "settled"})
            failed_read = False
            lane.settle_ticket_threads(REPO, 8, 7, ledger)
            self.assertEqual(ledger["ticket-settled:retry"], "settled")
        for _ in range(2):
            fixture.q.reconcile_launch_attempts(state, set(), statuses, None)
        rows = [row["data"]["job_id"] for row in fixture.rows("job_ended")]
        self.assertCountEqual(rows, jobs.keys())
        print(f"RUNNER_PORT={enabled}: {len(jobs)} expected, {len(rows)} recorded, 0 lost, 0 duplicate job_ended rows")
