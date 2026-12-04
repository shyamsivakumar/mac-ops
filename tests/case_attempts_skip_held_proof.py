import importlib.machinery
import importlib.util
import json
import unittest
from pathlib import Path
from unittest.mock import patch

REPO = "digitized/Concerning"


class AttemptsSkipHeldProof(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        path = Path(__file__).resolve().parents[1] / "coordinator/overnight/overnight"
        loader = importlib.machinery.SourceFileLoader("overnight_attempts_skip_held", str(path))
        spec = importlib.util.spec_from_loader(loader.name, loader)
        cls.overnight = importlib.util.module_from_spec(spec)
        loader.exec_module(cls.overnight)

    def findings(self, *tickets):
        board = [{"repo": REPO, "number": n, "key": f"NING-{key}"} for n, key, _ in tickets]
        starts = [{"body": f"Starting sol attempt {n}"} for n in range(1, 12)]
        rows = [{"number": n, "comments": starts, **fields} for n, _, fields in tickets]

        def issue_list(argv, _timeout, _deadline):
            self.assertEqual(argv[1:5], ["issue", "list", "-R", REPO])
            fields = argv[argv.index("--json") + 1].split(",")
            return json.dumps([{k: v for k, v in row.items() if k in fields} for row in rows])

        with patch.object(self.overnight, "run", side_effect=issue_list), patch.object(
            self.overnight, "read_decisions_checked", return_value=(Path("fixture"), [], "")
        ), patch.object(self.overnight, "read_pull_requests", return_value=([], False)):
            _, findings = self.overnight.check_attempts(board, [(REPO, "NING")], 60)
        return findings

    def assert_only_alert(self, findings, number, key):
        self.assertEqual(
            [(row["check"], row["subject"], row["detail"]) for row in findings],
            [("attempts", f"{REPO}#{number}", f"NING-{key} was started 11 times and has no open pull request")],
        )

    def test_held_record_is_skipped(self):
        record = {"repo": REPO, "number": 32, "key": "NING-1", "attempts": 11, "held": True}
        self.assertEqual(self.overnight.attempt_findings([record]), [])

    def test_resuming_held_ticket_restores_alert(self):
        for stage in ("stage:hold", "stage:backlog"):
            with self.subTest(stage=stage):
                self.assertEqual(self.findings((32, 1, {"labels": [{"name": stage}]})), [])
                self.assert_only_alert(self.findings((32, 1, {"labels": [{"name": "stage:todo"}]})), 32, 1)

    def test_unreadable_labels_leave_alert_eligible(self):
        for fields in ({}, {"labels": None}, {"labels": "stage:hold"}, {
            "labels": [{"name": "stage:hold"}, {"name": None}],
        }):
            with self.subTest(fields=fields):
                self.assert_only_alert(self.findings((32, 1, fields)), 32, 1)

    def test_held_labels_are_scoped_to_their_ticket(self):
        findings = self.findings(
            (32, 1, {"labels": [{"name": "stage:todo"}, {"name": "stage:hold"}]}),
            (33, 2, {"labels": [{"name": "stage:todo"}, {"name": "priority:1"}]}),
            (34, 3, {"labels": [{"name": "stage:backlog"}]}),
        )
        self.assert_only_alert(findings, 33, 2)
