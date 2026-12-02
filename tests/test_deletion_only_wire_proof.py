"""Proof tests wiring deletion-only exception into coordq, lane_driver, and AGENT-RULES.md (Refs #1356)."""
import importlib.machinery
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "coordinator/overnight"))
sys.path.insert(0, str(ROOT / "coordinator/bin"))
import lane_driver as lane  # noqa: E402

HEAD = "b" * 40


def load_coordq():
    loader = importlib.machinery.SourceFileLoader("coordq_del_wire", str(ROOT / "coordinator/bin/coordq"))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


class DeletionOnlyWireTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        with patch.dict(os.environ, {"COORDQ_DIR": cls.tmp.name,
                                     "COORDINATOR_MODELS": str(ROOT / "coordinator/models.json")}):
            cls.q = load_coordq()

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def setUp(self):
        with self.q.Lock(True):
            queue = self.q.load()
            queue.pop("sizeStatuses", None)
            self.q.save(queue)

    def test_coordq_size_class_pr_size_and_status_for_deletion_only(self):
        files = [
            *[{"filename": f"old/mod_{i}.py", "status": "removed", "additions": 0, "deletions": 400} for i in range(12)],
            {"filename": "tests/test_old.py", "status": "removed", "additions": 0, "deletions": 120},
            {"filename": "src/router.py", "status": "modified", "additions": 10, "deletions": 25, "patch": "@@ -1 +1 @@"},
        ]
        self.assertEqual(self.q.size_class(files, whole=False), "ok")
        with patch.object(self.q, "gh_json", return_value=files):
            ev = self.q.pr_size("shyamsivakumar/mac-ops", 77, {"labels": []})
        self.assertEqual(ev["size"], "ok")
        self.assertTrue(ev["deletionOnly"])
        self.assertEqual(ev["lines"], 0)  # counted lines are new lines only (Shyam, 2026-12-02): deletions are not charged

        done = subprocess.CompletedProcess([], 0, json.dumps({"state": "success", "context": "mac-ops/size"}), "")
        with patch.object(self.q.gh_gateway, "run", return_value=done) as run:
            res = self.q.post_size_status("shyamsivakumar/mac-ops", HEAD, ev)
        self.assertEqual(res, "success")
        argv = run.call_args.args[0]
        fields = {argv[i + 1].split("=", 1)[0]: argv[i + 1].split("=", 1)[1] for i, a in enumerate(argv) if a == "-f"}
        self.assertIn("deletion-only exception", fields["description"])

        # Non-bool deletionOnly is refused without calling GitHub
        bad_ev = {**ev, "deletionOnly": "true"}
        with patch.object(self.q.gh_gateway, "run") as run2:
            self.assertIsNone(self.q.post_size_status("shyamsivakumar/mac-ops", HEAD, bad_ev))
            self.assertEqual(run2.call_count, 0)

        # Modified binary file (no patch, 0 additions/deletions) disqualifies deletion-only
        with_bin = [*files, {"filename": "assets/blob.bin", "status": "modified", "additions": 0, "deletions": 0}]
        # Not deletion-only any more; with new-lines-only counting it is over the 3-file cap rather than the line re-cut.
        self.assertEqual(self.q.size_class(with_bin, whole=False), "over_cap")

    def test_lane_driver_fail_size_paginates_over_100_files_and_exempts_deletion_only(self):
        page1 = [{"filename": f"old/a_{i}.py", "status": "removed", "additions": 0, "deletions": 50} for i in range(100)]
        page2 = [
            *[{"filename": f"old/b_{i}.py", "status": "removed", "additions": 0, "deletions": 50} for i in range(25)],
            {"filename": "kept/wire.py", "status": "modified", "additions": 10, "deletions": 15, "patch": "@@ -1 +1 @@"},
        ]
        report = "Major: PR is 6,275 lines, over the 150-line size cap.\n\nVERDICT: FAIL"
        with patch.object(lane, "SNAPSHOT", {"repos": {"shyamsivakumar/alpha-agent": {"prs": [{"number": 501, "body": "Refs #500", "labels": []}]}}}), \
             patch.object(lane, "run", return_value=json.dumps([page1, page2])) as mocked_run:
            ledger = {}
            self.assertEqual(lane.fail_size("shyamsivakumar/alpha-agent", 501, HEAD, ledger, report), "ok")
            self.assertIn("--paginate", mocked_run.call_args.args[0])
            self.assertIn("--slurp", mocked_run.call_args.args[0])

        # Page 2 containing an added file disqualifies deletion-only -> recut
        page2_bad = [*page2, {"filename": "kept/new.py", "status": "added", "additions": 5, "deletions": 0, "patch": "@@"}]
        with patch.object(lane, "SNAPSHOT", {"repos": {"shyamsivakumar/alpha-agent": {"prs": [{"number": 502, "body": "Refs #500", "labels": []}]}}}), \
             patch.object(lane, "run", return_value=json.dumps([page1, page2_bad])):
            ledger = {}
            self.assertEqual(lane.fail_size("shyamsivakumar/alpha-agent", 502, HEAD, ledger, report), "recut")

        # Malformed non-list paginated reply fails closed to ValueError -> "ok" without caching bad ledger state
        with patch.object(lane, "run", return_value=json.dumps({"error": "bad"})):
            with self.assertRaises(ValueError):
                lane.api_json_pages("repos/a/b/pulls/1/files?per_page=100")

    def test_agent_rules_documents_deletion_only_exception(self):
        rules = (ROOT / "coordinator/config/AGENT-RULES.md").read_text()
        self.assertIn("Deletion-only exception (Shyam, 2026-12-01)", rules)
        self.assertIn("Deletion-only: yes", rules)
        self.assertIn("Bot 1 and parity proofs", rules)


if __name__ == "__main__":
    unittest.main()
