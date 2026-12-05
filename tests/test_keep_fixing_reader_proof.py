from contextlib import ExitStack, redirect_stderr
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
OVERNIGHT = str(ROOT / "coordinator" / "overnight")
if OVERNIGHT not in sys.path:
    sys.path.insert(0, OVERNIGHT)
import lane_driver as lane  # noqa: E402

REPO = "shyamsivakumar/alpha-agent"
NUMBER = 731
HEAD_FAIL = "3a817a49" + "0" * 32
HEAD_NEXT = "4b928b5a" + "0" * 32


class _Run:
    def __init__(self, stdout="", stderr="", returncode=0):
        self.stdout = stdout
        self.stderr = stderr
        self.returncode = returncode


class KeepFixingReaderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        loader = SourceFileLoader("coordq_keep_fixing_reader_test", str(ROOT / "coordinator" / "bin" / "coordq"))
        spec = spec_from_loader(loader.name, loader)
        cls.coordq = module_from_spec(spec)
        with patch.object(lane.gh_gateway, "set_runner"), patch.object(lane.gh_gateway, "set_etag_dir"):
            loader.exec_module(cls.coordq)

    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.scratch = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        stack.enter_context(patch.dict(os.environ, {
            "COORD_JOURNAL_DIR": str(self.scratch / "journal"),
            "COORD_INBOX_HOOK": "off",
        }))
        stack.enter_context(patch.object(lane, "DECISIONS_PATH", str(self.scratch / "decisions.json")))
        stack.enter_context(patch.object(lane.journal, "installation_receipt", return_value={}))
        stack.enter_context(patch.object(lane, "CFG", {REPO: {"key": "AT", "projectId": "fixture"}}))
        stack.enter_context(patch.object(lane, "MERGE_REPOS", [REPO]))
        stack.enter_context(patch.object(lane, "DRY", False))
        stack.enter_context(patch.object(lane, "builder_thread", return_value=("726", "builder-1")))
        stack.enter_context(patch.object(lane, "superseded_by", return_value=False))
        stack.enter_context(patch.object(lane, "publisher_status", return_value=None))
        stack.enter_context(patch.object(lane, "prereview_findings", return_value=None))
        stack.enter_context(patch.object(lane, "round_cap_to_board", return_value=False))
        stack.enter_context(patch.object(lane, "card_on_board", return_value=False))
        stack.enter_context(patch.object(lane.alarms, "_has_alarm", return_value=False))
        stack.enter_context(patch.object(lane, "scope_refused", return_value=False))
        stack.enter_context(patch.object(lane, "gatekeep_gave_up", return_value=False))
        stack.enter_context(patch.object(lane, "journal_verdict"))
        stack.enter_context(patch.object(lane, "stall_receipts", return_value={}))
        stack.enter_context(patch.object(lane, "fail_size", return_value="ok"))
        self.sent = stack.enter_context(patch.object(lane, "send", side_effect=self._record_send))

    def _record_send(self, _thread, _msg, _title, ledger, key, **_kwargs):
        ledger[key] = "queued #99"
        return ledger[key]

    def _lane_pr(self, head, labels=()):
        return {
            "number": NUMBER,
            "state": "OPEN",
            "headRefOid": head,
            "headRefName": "neon/at194-726",
            "baseRefName": "main",
            "mergeable": "MERGEABLE",
            "isDraft": False,
            "body": f"Refs #726\nBuilder check: PASS {head}",
            "labels": [{"name": name} for name in labels],
            "additions": 10,
            "deletions": 2,
        }

    def _act(self, head, ledger, *, verdict, labels=(), snapshot_labels=None):
        fresh_pr = self._lane_pr(head, labels=labels)
        snap_pr = self._lane_pr(head, labels=labels if snapshot_labels is None else snapshot_labels)
        snapshot = {"repos": {REPO: {"prs": [snap_pr], "issues": [{"number": 726, "labels": []}]}}}
        with patch.object(lane, "SNAPSHOT", snapshot), \
             patch.object(lane, "pr_action_skip", return_value=(fresh_pr, None)), \
             patch.object(lane, "gate_verdict", return_value=verdict):
            return lane.act_on_pr(REPO, NUMBER, ledger, allow_merge_repo=True)

    def _gatekeep_candidates(self, head, ledger, *, labels=()):
        pr = {
            "draft": False,
            "state": "open",
            "number": NUMBER,
            "head": {"sha": head},
            "base": {"ref": "main"},
            "title": "AT-194 staging canary",
            "body": f"Builder check: PASS {head}\n",
            "changed_files": 1,
            "labels": [{"name": name} for name in labels],
        }
        cfg = {"repos": {REPO: {"key": "AT", "projectId": "fixture"}}}

        def run_stub(argv, **_kwargs):
            if argv[:3] == ["gh", "api", "user"]:
                return _Run("shyamsivakumar\n")
            ep = argv[-1]
            if ep == f"repos/{REPO}/pulls?state=open&per_page=100":
                return _Run(json.dumps([[pr]]))
            if ep.endswith(("/files?per_page=100", "/statuses?per_page=100")):
                return _Run("[[]]")
            raise AssertionError(f"unexpected endpoint: {ep}")

        with tempfile.TemporaryDirectory() as qdir, \
             patch.object(self.coordq, "DIR", qdir), \
             patch.object(self.coordq.gh_gateway, "run", run_stub), \
             patch.object(self.coordq, "gate_proof", return_value=("none", "", "path")), \
             patch.object(self.coordq, "gate_prompt_state", return_value=self.coordq.prompt_paths.CLEAR), \
             patch.object(self.coordq, "backstop_model", return_value={"instanceId": "fixture", "model": "m"}), \
             patch.object(self.coordq, "gate_args", return_value={}), \
             redirect_stderr(io.StringIO()) as err:
            events = list(self.coordq.gate_candidates(cfg, ledger))
        return events, err.getvalue()

    def test_capped_pr_without_keep_fixing_stays_capped(self):
        ledger = {f"rounds:{REPO}#{NUMBER}": {"count": 4, "head": HEAD_FAIL}}
        result = self._act(HEAD_FAIL, ledger, verdict=("FAIL", {"threadId": "gate-1"}, "[major] x.py:1 bug\nVERDICT: FAIL"))
        self.assertIn("no fix round after 4 failed reviews", result)
        self.assertIn(f"roundcap:{REPO}#{NUMBER}", ledger)
        self.sent.assert_not_called()

        wait_result = self._act(HEAD_NEXT, ledger, verdict=("absent", None, ""))
        self.assertIn("no fix round after 4 failed reviews", wait_result)
        self.sent.assert_not_called()

        events, stderr = self._gatekeep_candidates(HEAD_NEXT, ledger, labels=())
        self.assertEqual([(e["kind"], e["reason"]) for e in events], [("skip", "at the gate round cap")])
        self.assertIn(f"skip {REPO}#{NUMBER}: at the gate round cap, no gate queued", stderr)

    def test_capped_pr_with_keep_fixing_unlocks_fixer_and_gate(self):
        ledger = {
            f"rounds:{REPO}#{NUMBER}": {"count": 4, "head": HEAD_FAIL},
            f"roundcap:{REPO}#{NUMBER}": {"repo": REPO, "pr": NUMBER, "head": HEAD_FAIL, "rounds": 4, "at": 1.0},
        }
        # Stale snapshot without the label still unlocks via fresh PR labels from pr_action_skip.
        result = self._act(
            HEAD_FAIL, ledger,
            verdict=("FAIL", {"threadId": "gate-1"}, "[major] x.py:1 bug\nVERDICT: FAIL"),
            labels=(lane.KEEP_FIXING_LABEL,),
            snapshot_labels=(),
        )
        self.assertIn(f"#{NUMBER} fix: queued #99", result)
        self.assertNotIn(f"roundcap:{REPO}#{NUMBER}", ledger)
        self.assertIn(f"fix:{REPO}#{NUMBER}:{HEAD_FAIL}", ledger)
        self.sent.assert_called_once()

        # Once the fixer pushes a new head, lane waits for gatekeep and gatekeep queues the gate.
        wait_result = self._act(HEAD_NEXT, ledger, verdict=("absent", None, ""), labels=(lane.KEEP_FIXING_LABEL,))
        self.assertIn("waiting for gatekeep", wait_result)
        events, _ = self._gatekeep_candidates(HEAD_NEXT, ledger, labels=(lane.KEEP_FIXING_LABEL,))
        self.assertEqual([e["kind"] for e in events], ["candidate"])

    def test_unreadable_round_count_holds_without_label_and_unlocks_with_label(self):
        bad_ledger = {f"rounds:{REPO}#{NUMBER}": {"count": None}}
        hold_fail = self._act(HEAD_FAIL, bad_ledger, verdict=("FAIL", {"threadId": "gate-1"}, "[major] x.py:1 bug\nVERDICT: FAIL"))
        self.assertEqual(hold_fail, f"#{NUMBER}: at the gate round cap (round count unreadable)")
        hold_wait = self._act(HEAD_NEXT, bad_ledger, verdict=("absent", None, ""))
        self.assertEqual(hold_wait, f"#{NUMBER}: at the gate round cap (round count unreadable)")
        self.sent.assert_not_called()

        events_capped, _ = self._gatekeep_candidates(HEAD_NEXT, bad_ledger, labels=())
        self.assertEqual([(e["kind"], e["reason"]) for e in events_capped], [("skip", "at the gate round cap (round count unreadable)")])

        waived_fail = self._act(
            HEAD_FAIL, bad_ledger,
            verdict=("FAIL", {"threadId": "gate-1"}, "[major] x.py:1 bug\nVERDICT: FAIL"),
            labels=(lane.KEEP_FIXING_LABEL,),
        )
        self.assertIn(f"#{NUMBER} fix: queued #99", waived_fail)
        self.sent.assert_called_once()

        strict_ledger = {f"rounds:{REPO}#{NUMBER}": {"count": None}}
        with patch.object(lane.gate_policy, "STRICT_SIZE_REPOS", frozenset({REPO})):
            strict_waived = self._act(
                HEAD_FAIL, strict_ledger,
                verdict=("FAIL", {"threadId": "gate-1"}, "[major] x.py:1 bug\nVERDICT: FAIL"),
                labels=(lane.KEEP_FIXING_LABEL,),
            )
        self.assertIn(f"#{NUMBER} fix: queued #99", strict_waived)

        waived_wait = self._act(HEAD_NEXT, bad_ledger, verdict=("absent", None, ""), labels=(lane.KEEP_FIXING_LABEL,))
        self.assertIn("waiting for gatekeep", waived_wait)

        events_waived, _ = self._gatekeep_candidates(HEAD_NEXT, bad_ledger, labels=(lane.KEEP_FIXING_LABEL,))
        self.assertEqual([e["kind"] for e in events_waived], ["candidate"])

    def test_lane_cap_waived_handles_malformed_inputs(self):
        self.assertTrue(lane.cap_waived({"labels": [{"name": lane.KEEP_FIXING_LABEL}]}))
        self.assertTrue(lane.cap_waived({"labels": ["bad", None, {}, {"name": lane.KEEP_FIXING_LABEL}]}))
        for bad in (None, "not-a-dict", {}, {"labels": None}, {"labels": True}, {"labels": ["bad", None, {}]}):
            with self.subTest(bad=bad):
                self.assertFalse(lane.cap_waived(bad))


if __name__ == "__main__":
    unittest.main()
