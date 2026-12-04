import importlib.util
import json
import os
import sys
import tempfile
import unittest
from collections import Counter, deque
from contextlib import ExitStack, nullcontext
from importlib.machinery import SourceFileLoader
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(sys.argv.pop(1)).resolve() if len(sys.argv) > 1 else Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "coordinator" / part) for part in ("bin", "overnight")]
import gate_policy
import lane_driver as lane
import lane_merge

loader = SourceFileLoader("coordq_proof", str(ROOT / "coordinator/bin/coordq"))
spec = importlib.util.spec_from_loader(loader.name, loader)
queue = importlib.util.module_from_spec(spec)
loader.exec_module(queue)

REPO, NUMBER, HEAD = "shyamsivakumar/mac-ops", 7, "a" * 40
KEY = f"gate:{REPO}#{NUMBER}:{HEAD}"
VOTE = f"vote:{REPO}#{NUMBER}:{HEAD}:2"
SETTINGS = {"key": "MO"}
NAMES = {"installed selftest", "ruff findings"}
VERIFY_RECEIPT = lane.gate_receipt_names
VERIFY_QUEUE_RECEIPT = getattr(queue, 'retry_receipt_names', None)
PASS_JSON = '```json\n{"verdict":"PASS","findings":[]}\n```'
FAIL_JSON = '```json\n{"verdict":"FAIL","findings":[]}\n```'


def reply(name="", head=HEAD, outcome="PASS"):
    citation = f"CHECK RECORD: {head} {name} | passed\n" if name else ""
    block = PASS_JSON if outcome == "PASS" else FAIL_JSON
    return f"{block}\n{citation}PROVIDES: {outcome} {head}\nCHECK: {outcome} {head}\nVERDICT: {outcome}"


def queue_finished(report, receipts, settings=SETTINGS, *, head=HEAD):
    if not hasattr(queue, "gate_retry_decided"):
        return queue.has_verdict(report)
    return queue.gate_retry_decided(report, REPO, NUMBER, head, "main", settings, receipts)


class GateRetryProof(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        directory = stack.enter_context(tempfile.TemporaryDirectory())
        self.receipt_file = Path(directory) / "dispatch-receipts.json"
        self.receipts = {KEY: "primary", "base:primary": "main"}
        self.replies = {"primary": reply()}
        self.active = set()
        self.read_names = stack.enter_context(patch.object(lane, "gate_receipt_names", return_value=NAMES))
        stack.enter_context(patch.object(queue, "retry_receipt_names", side_effect=self.read_names, create=True))
        stack.enter_context(patch.object(queue, "call", side_effect=self.read_thread))
        for target, value in (
            ("RECEIPTS", str(self.receipt_file)),
            ("gate_in_flight", lambda thread: thread in self.active),
            ("last_reply", self.replies.__getitem__),
            ("thread_missing", lambda _: False),
            ("gate_score_on", lambda *_: False),
        ):
            stack.enter_context(patch.object(lane, target, value))
        stack.enter_context(patch.object(lane_merge, "runner_reader", return_value=None))

    def verdict(self, settings=SETTINGS):
        self.receipt_file.write_text(json.dumps(self.receipts), encoding="utf-8")
        with lane.lane_config({REPO: settings}):
            return lane.gate_verdict(REPO, NUMBER, HEAD, "main", {})

    def read_thread(self, _tool, payload, **_kwargs):
        thread = payload["threadId"]
        status = "running" if thread in self.active else "completed"
        return 0, json.dumps({"thread": {"status": status},
                              "items": [{"type": "assistant_message", "text": self.replies.get(thread, "")}]})

    def queue_finished(self, settings=SETTINGS):
        return queue_finished(self.replies[self.receipts[KEY]], self.receipts, settings)

    def test_uncited_terminal_pass_requeues_and_later_pass_finishes(self):
        for bad_reply in (reply(), PASS_JSON, reply("installed selftest", "b" * 40), reply("invented")):
            with self.subTest(bad_reply=bad_reply):
                self.replies["primary"] = bad_reply
                self.assertFalse(self.queue_finished())
                self.assertEqual(self.verdict()[0], "none")
        self.replies["primary"] = reply("installed selftest")
        self.assertTrue(self.queue_finished())
        self.assertEqual(self.verdict()[0], "PASS")

    def test_missing_receipt_requeues_and_actual_failure_finishes(self):
        self.replies["primary"] = reply("installed selftest")
        self.read_names.return_value = set()
        self.assertFalse(self.queue_finished())
        self.assertEqual(self.verdict()[0], "none")
        self.replies["primary"] = reply(outcome="FAIL")
        self.assertTrue(self.queue_finished())
        self.assertEqual(self.verdict()[0], "FAIL")

    def test_receipt_read_and_git_comparison_control_retry(self):
        checked = "b" * 40
        proof_path = "evidence/MO-1704/check-proof.md"
        receipt = f"""Command: `python3 scripts/mac_ops_fast_check.py`
Checked commit: `{checked}`
Working tree clean when the checks ran: yes
Run result: passed

| Check | Command | Result | Detail | Seconds |
| --- | --- | --- | --- | --- |
| installed selftest | `installed_selftest(ROOT)` | passed | exit 0 | 1.0 |
"""
        pr = {"headRefOid": HEAD, "body": "Refs #1704",
              "statusCheckRollup": [{"context": "mac-ops/size", "state": "SUCCESS"}]}
        compare = {"merge_base_commit": {"sha": checked}, "files": [{"filename": proof_path, "status": "modified"}]}
        self.replies["primary"] = reply("installed selftest")
        with patch.object(lane, "gate_receipt_names", VERIFY_RECEIPT), \
             patch.object(lane, "pr_action_skip", return_value=(pr, None)), \
             patch.object(lane.proof_file, "fetch", return_value=("found", receipt)) as fetch, \
             patch.object(lane, "api_json", return_value=compare), \
             patch.object(queue, "retry_receipt_names", VERIFY_QUEUE_RECEIPT), \
             patch.object(queue.gh_gateway, "read_json", return_value=pr), \
             patch.object(queue, "gh_json", return_value=[compare]):
            self.assertEqual(self.verdict()[0], "PASS")
            self.assertTrue(self.queue_finished())
            compare["files"].append({"filename": "coordinator/bin/coordq", "status": "modified"})
            self.assertEqual(self.verdict()[0], "none")
            self.assertFalse(self.queue_finished())
            compare["files"].pop()
            fetch.return_value = ("unreadable", "read timed out")
            self.assertFalse(self.queue_finished())
            fetch.return_value = ("found", receipt)
            pr["statusCheckRollup"] = []
            self.assertFalse(self.queue_finished())

    def test_alternate_is_eligible_after_uncited_or_invented_primary(self):
        self.receipts.update({f"{KEY}:lane": "alternate", "base:alternate": "main"})
        self.replies["alternate"] = reply("installed selftest")
        for unverified_name in ("", "invented"):
            self.replies["primary"] = reply(unverified_name)
            with self.subTest(unverified_name=unverified_name):
                result, gate, report = self.verdict()
                self.assertEqual((result, gate["threadId"]), ("PASS", "alternate"))
                self.assertEqual(gate_policy.check_record_count(report, HEAD), 1)
                self.assertTrue(self.queue_finished())

    def test_alternate_failure_does_not_finish_uncited_primary(self):
        self.receipts.update({f"{KEY}:lane": "alternate", "base:alternate": "main"})
        self.replies["alternate"] = reply(outcome="FAIL")
        self.assertEqual(self.verdict()[0], "none")
        self.assertFalse(self.queue_finished())

    def test_voted_pass_preserves_citations_when_primary_omits_record(self):
        self.receipts.update({VOTE: "second", VOTE[:-1] + "3": "third", "voters:primary": 3,
                              "base:second": "main", "base:third": "main"})
        self.replies.update(second=reply("installed selftest"), third=reply("ruff findings"))
        result, _, report = self.verdict()
        self.assertEqual(result, "PASS")
        self.assertEqual(gate_policy.check_record_count(report, HEAD), 2)
        self.assertTrue(self.queue_finished())

    def test_vote_without_cited_quorum_retries_with_single_reviewer(self):
        self.receipts.update({VOTE: "second", VOTE[:-1] + "3": "third", "voters:primary": 3,
                              "base:second": "main", "base:third": "main"})
        self.replies.update(primary=reply("installed selftest"), second=reply(), third=reply())
        self.assertEqual(self.verdict()[0], "none")
        self.assertFalse(self.queue_finished())
        self.receipts.update({KEY: "retry", f"{KEY}:primary:retry:1": "retry", "base:retry": "main"})
        self.replies["retry"] = reply("ruff findings")
        self.assertEqual(self.verdict()[0], "PASS")
        self.assertTrue(self.queue_finished())

    def test_running_alternate_defers_retry_and_guard_can_be_disabled(self):
        self.receipts.update({f"{KEY}:lane": "alternate", "base:alternate": "main"})
        self.active.add("alternate")
        self.assertEqual(self.verdict()[0], "running")
        self.assertTrue(self.queue_finished())
        self.active.clear()
        self.replies["alternate"] = reply()
        settings = {**SETTINGS, "checkCountGuard": "off"}
        self.assertEqual(self.verdict(settings)[0], "PASS")
        self.assertTrue(self.queue_finished(settings))

    def test_gatekeep_persists_one_retry_and_accepts_the_next_reply(self):
        event = {
            "kind": "candidate", "pr": f"{REPO}#{NUMBER}", "head": HEAD, "key": KEY,
            "args": {"title": "gate", "message": f"git diff origin/main...{HEAD}",
                     "modelSelection": {"instanceId": "proof", "model": "initial"}},
        }
        model = {"instanceId": "proof", "model": "next"}
        self.receipt_file.write_text(json.dumps(self.receipts), encoding="utf-8")

        def read_thread(*_args, **_kwargs):
            report = self.replies[self.receipts[KEY]]
            return 0, json.dumps({"thread": {"status": "completed"},
                                  "items": [{"type": "assistant_message", "text": report}]})

        def gatekeep():
            queue.gatekeep_run(SimpleNamespace(dry_run=False), {"repos": {REPO: SETTINGS}}, (REPO, str(NUMBER)))

        with ExitStack() as stack:
            for name, value in (
                ("DIR", str(self.receipt_file.parent)),
                ("lane_ledger", dict),
                ("call", read_thread),
                ("gate_candidates", lambda *_: iter([{**event, "args": dict(event["args"])}])),
                ("post_size_status", lambda *_: None),
                ("prereview_gate", lambda *_: True),
                ("failed_gate_reviewer", lambda *_: model),
                ("flush_provider_blocks", lambda: None),
            ):
                stack.enter_context(patch.object(queue, name, value))
            stack.enter_context(patch.object(queue.model_list, "blocked_lock", nullcontext))
            stack.enter_context(patch.object(queue.model_list, "is_blocked", return_value=False))
            stack.enter_context(patch.object(queue.journal, "assigned_arm", return_value=None))
            stack.enter_context(patch.object(queue.journal, "emit"))
            queue.save({"gatedHeads": {KEY: 1}, "items": [], "next": 2})
            gatekeep()
            state = queue.load()
            self.assertEqual(queue.gate_state(state["gatedHeads"][KEY]).get("retryOf"), "primary")
            retry_key = f"{KEY}:primary:retry:1"
            self.assertEqual([item["args"]["clientRequestId"] for item in state["items"]], [retry_key])
            gatekeep()
            self.assertEqual(queue.load(), state)
            self.receipts.update({KEY: "retry", retry_key: "retry", "base:retry": "main"})
            self.receipt_file.write_text(json.dumps(self.receipts), encoding="utf-8")
            self.replies["retry"] = reply("installed selftest")
            state["items"].clear()
            queue.save(state)
            gatekeep()
            self.assertEqual(queue.load(), state)


def replay_journal(path, through):
    selected = deque(maxlen=20)
    with path.open(encoding="utf-8") as journal:
        for line_no, text in enumerate(journal, 1):
            if line_no > through:
                break
            if '"gate_verdict"' in text and REPO in text:
                row = json.loads(text)
                if row["event"] == "gate_verdict" and row["repo"] == REPO:
                    selected.append((line_no, row))
    counts = Counter()
    assert len(selected) == 20, len(selected)
    print("| Journal line | PR | Head | Verdict | Cited check rows | Retry eligible |")
    print("| --- | --- | --- | --- | --- | --- |")
    for line_no, row in selected:
        head, data = row["head"], row["data"]
        outcome = data["verdict"]
        if outcome == "PASS":
            lines = data["lines"]
            assert queue.has_verdict(lines), line_no
            records = gate_policy.check_record_count(lines, head)
            retry = not queue.has_verdict(lines, head)
            assert records or retry, line_no
            counts["uncited_pass_retries"] += int(not records and retry)
        else:
            records, retry = "n/a", "n/a"
        counts[outcome] += 1
        print(f"| {line_no} | #{row['pr']} | `{head}` | {outcome} | {records} | {retry} |")
    print(f"\nPASS={counts['PASS']} FAIL={counts['FAIL']} SPLIT={counts['SPLIT']} "
          f"uncited_PASS_retry_eligible={counts['uncited_pass_retries']}")


if __name__ == "__main__":
    if journal_path := os.environ.get("MO1704_REPLAY_JOURNAL"):
        replay_journal(Path(journal_path), int(os.environ["MO1704_REPLAY_THROUGH"]))
    else:
        unittest.main(verbosity=2)
