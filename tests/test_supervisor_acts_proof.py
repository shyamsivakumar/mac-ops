"""Replay the December 2 coordinator stall with a local queue and journal."""
import plistlib
from datetime import datetime
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from tests.test_gatekeep_backstop_reviewer import load_coordq
from tests.test_supervisor_events_proof import load_supervisor, row

REPO = "shyamsivakumar/mac-ops"
HEADS = {1494: "9106d7a350bcd097ed3d490bb044f50780bf1223",
         1503: "e68aaf0a9d9ad1509c888cfe7c0c5263fb25ec20",
         1490: "b28064dec5ed26d234e914f0616c30b48588a1eb"}


def at(clock):
    return datetime.fromisoformat(f"2026-12-02T{clock}+03:00").timestamp()


def gate(number):
    return f"gate:{REPO}#{number}:{HEADS[number]}"


class SupervisorActsProof(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.queue = root / "queue.json"
        self.journal = root / "events-2026-12.jsonl"
        self.sup = load_supervisor()
        self.root = root
        self.now = at("12:27:35")
        self.state = {"next": 19771, "items": [], "gatedHeads": {gate(1494): 19733, gate(1503): 19748},
                      "scopeHeads": {gate(1490): {"refused": [{"item": "scope", "detail": "outside the ticket's stated scope: coordinator/bin/journal.py"}], "carded": True}}}
        self.queue.write_text(json.dumps(self.state))
        self.logs, self.calls = [], []
        for fixture in (patch.dict(os.environ, {"COORD_JOURNAL_DIR": str(root), "COORD_INBOX_HOOK": "off"}),
                        patch.object(self.sup.journal.time, "time", side_effect=lambda: self.now),
                        patch.object(self.sup.journal, "installation_receipt", return_value={})):
            fixture.start()
            self.addCleanup(fixture.stop)

    def append(self, clock, event, **fields):
        with self.journal.open("a") as handle:
            handle.write(json.dumps(row(at(clock), event, repo=fields.pop("repo", REPO), **fields)) + "\n")

    def seed(self):
        for number, clock in [(1499, "09:57:02"), (1489, "10:28:05"), (1501, "10:59:13"), (1506, "11:04:31")]:
            self.append(clock, "ticket_started", ticket=number, attempt=1, kind="build")
        for number, start, end in [(1501, "10:59:13", "11:15:10"), (1507, "11:04:42", "11:17:14"),
                                   (1506, "11:04:32", "11:22:48")]:
            attempt = f"ticket:{REPO}#{number}:a1"
            self.append(start, "attempt_started", ticket=number, attempt=attempt, kind="build")
            self.append(end, "attempt_ended", repo=None, attempt=attempt,
                        data={"outcome": "completed", "seconds": at(end) - at(start)})
        attempt = "gate:shyamsivakumar/mac-ops#1505:3fb76bb8b857c158bc5965a152ba01e3d59fd16f"
        self.append("11:31:12", "attempt_started", pr=1505, attempt=attempt, kind="gate")
        self.append("11:33:15", "attempt_ended", repo=None, attempt=attempt, data={"outcome": "completed", "seconds": 123})
        for number, clock in [(1494, "09:50:46"), (1503, "10:22:41")]:
            self.append(clock, "gate_queued", pr=number, head=HEADS[number], kind="gate")
        self.append("10:41:28", "scope_checked", pr=1490, head=HEADS[1490], kind="gate", data={"refused": 1})

    def recover(self, action, key, record, queue):
        self.calls.append((action, key))
        return action

    def dispatch_pass(self):
        return self.sup.pass_once(self.queue, self.recover, log=self.logs.append, now=self.now)

    def test_incident_replay(self):
        self.seed()
        self.assertEqual(len(self.dispatch_pass()), 7)
        self.assertCountEqual(self.calls, [
            *(("resend", f"ticket:{REPO}#{n}:a1") for n in (1489, 1499, 1501, 1506)),
            ("regate", gate(1494)), ("regate", gate(1503)), ("scope_to_builder", gate(1490)),
        ])
        self.assertEqual(self.dispatch_pass(), [])
        self.now = at("12:27:56")
        self.append("12:27:50", "ticket_started", ticket=1506, attempt=2, kind="build")
        self.append("12:27:55", "dropped", ticket=1506, attempt=2, kind="build", item=19772)
        self.assertEqual(len(self.dispatch_pass()), 1)
        self.assertEqual(self.calls[-1], ("relaunch", f"ticket:{REPO}#1506:a2"))
        self.assertEqual(self.dispatch_pass(), [])
        self.assertEqual(sum(json.loads(line)["actor"] == "supervisor" for line in self.journal.read_text().splitlines()), 8)

    def make_dispatcher(self):
        q = load_coordq()
        q.DIR = str(self.root)
        q.TICKETS_CONFIG = str(self.root / "tickets.json")
        Path(q.TICKETS_CONFIG).write_text(json.dumps({"repos": {REPO: {"key": "MO"}}}))
        self.receipts = {f"ticket:{REPO}#{n}:a1": f"builder-{n}" for n in (1489, 1499, 1501, 1506, 1488)}
        self.receipts.update({gate(n): f"reviewer-{n}" for n in (1494, 1503)})
        (self.root / "dispatch-receipts.json").write_text(json.dumps(self.receipts))
        self.head = HEADS[1490]

        self.build_prs = []
        self.issue_labels = ["stage:started"]

        def github(endpoint, **kwargs):
            if "/pulls?" in endpoint:
                return self.build_prs
            if "/pulls/" in endpoint:
                number = int(endpoint.rsplit("/", 1)[-1])
                return [{"number": number, "state": "open", "head": {"sha": self.head}, "body": "Refs #1488"}]
            if "/issues/" in endpoint:
                return [{"state": "open", "labels": [{"name": name} for name in self.issue_labels]}]
            raise AssertionError(endpoint)

        def candidate(config, ledger):
            repo, number = config["only"]
            yield {"kind": "candidate", "pr": f"{repo}#{number}", "key": gate(number),
                   "head": HEADS[number], "args": {"title": f"Review #{number}"}}

        self.finished = {"status": "failed"}

        def t3(tool, payload, **kwargs):
            self.assertEqual(tool, "t3_thread_read")
            self.assertIn(payload["threadId"], self.receipts.values())
            return 0, json.dumps({"thread": self.finished if payload["threadId"].startswith("reviewer-")
                                  else {"status": "completed"}, "items": []})

        for name, value in {"drain": lambda: None, "_kick_dispatch": lambda: None, "safe_refill": lambda _: None,
                            "probe_one_block": lambda: None, "flush_provider_blocks": lambda: None,
                            "gh_json": github, "call": t3,
                            "lane_ledger": dict, "gate_candidates": candidate, "post_size_status": lambda *args: None,
                            "failed_gate_reviewer": lambda *args: {"instanceId": "reviewer", "model": "test"},
                            "prereview_gate": lambda *args: True}.items():
            setattr(q, name, value)
        for fixture in (patch.object(q.gh_gateway, "remaining_or_none", return_value={}),
                        patch.object(q.model_list, "blocked_lock", side_effect=lambda: q.Lock(True, "test-model.lock")),
                        patch.object(q.model_list, "is_blocked", return_value=False),
                        patch.object(q.journal, "factory_experiments", return_value=[])):
            fixture.start()
            self.addCleanup(fixture.stop)
        return q

    def test_dispatch_queues_retries_and_sends_once(self):
        self.seed()
        q = self.make_dispatcher()
        root = Path(__file__).resolve().parents[1]
        service = plistlib.loads((root / "coordinator/launchd/dev.coordinator.dispatch.plist").read_bytes())
        program, *argv = service["ProgramArguments"]
        self.assertEqual(program.rsplit("/", 1)[-1], "supervisor.py")
        run_dispatch = self.sup.dispatch
        with patch.object(self.sup, "dispatch", side_effect=lambda _: run_dispatch(q)) as command, patch.object(
            self.sup, "pass_once", wraps=self.sup.pass_once
        ) as pass_once:
            self.assertEqual(self.sup.main(argv), 0)
            self.assertEqual(command.call_args.args[0].cmd_dispatch.__name__, "cmd_dispatch")
            pass_once.assert_called_once()
        queue = q.load()
        self.assertEqual(len(queue["items"]), 7)
        for number in (1494, 1503):
            retry = queue["gatedHeads"][gate(number)]
            self.assertNotEqual(retry["id"], self.state["gatedHeads"][gate(number)])
            self.assertEqual(retry["retryOf"], self.receipts[gate(number)])
            entry = next(item for item in queue["items"] if item["id"] == retry["id"])
            self.assertEqual(entry["args"]["clientRequestId"], f"{gate(number)}:{retry['retryOf']}:retry:1")
        sends = {item["args"]["threadId"]: item for item in queue["items"] if item["tool"] == "t3_thread_send"}
        self.assertEqual(set(sends), {f"builder-{n}" for n in (1489, 1499, 1501, 1506, 1488)})
        self.assertIn("coordinator/bin/journal.py", sends["builder-1488"]["args"]["message"])
        self.sup.dispatch(q)
        self.assertEqual(q.load(), queue)

    def test_dispatch_relaunches_dropped_harness_attempt_on_its_builder(self):
        self.seed()
        self.append("12:27:50", "ticket_started", ticket=1506, attempt=2, kind="build")
        self.append("12:27:55", "dropped", ticket=1506, attempt=2, kind="build", item=19772)
        self.now = at("12:27:56")
        q = self.make_dispatcher()
        self.sup.dispatch(q)
        queue = q.load()
        self.assertEqual(len(queue["items"]), 7)
        items = [item for item in queue["items"] if item["args"].get("threadId") == "builder-1506"]
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["title"], f"relaunch ticket:{REPO}#1506:a2")
        self.sup.dispatch(q)
        self.assertEqual(q.load(), queue)

    def test_dispatch_remembers_closed_ticket_attempt(self):
        self.append("11:10:00", "ticket_started", ticket=1499, attempt=1, kind="build")
        q = self.make_dispatcher()
        service = Path(__file__).resolve().parents[1] / "coordinator/launchd/dev.coordinator.dispatch.plist"
        entrypoint, *argv = plistlib.loads(service.read_bytes())["ProgramArguments"]

        def dispatch():
            if Path(entrypoint).name == "coordq":
                with patch.object(q.sys, "argv", [entrypoint, *argv]):
                    q.main()
            else:
                self.sup.dispatch(q)

        endpoint = f"repos/{REPO}/issues/1499"
        closed = [{"state": "closed", "labels": [{"name": "stage:started"}]}]
        with patch.object(q, "gh_json", return_value=closed) as github:
            dispatch()
            self.now = at("12:28:05")
            self.append("12:28:00", "dropped", ticket=1499, attempt=1, kind="build")
            dispatch()
        github.assert_called_once_with(endpoint)
        self.assertEqual(q.load()["items"], [])
        receipts = [row for line in self.journal.read_text().splitlines()
                    if (row := json.loads(line))["actor"] == "supervisor"]
        self.assertEqual([(row["event"], row["data"]["key"]) for row in receipts],
                         [("issue_already_closed", f"ticket:{REPO}#1499:a1")])

        self.now = at("12:28:35")
        self.append("12:28:10", "ticket_started", ticket=1499, attempt=2, kind="build")
        self.receipts[f"ticket:{REPO}#1499:a2"] = "builder-1499"
        (self.root / "dispatch-receipts.json").write_text(json.dumps(self.receipts))
        with patch.object(q, "gh_json", wraps=q.gh_json) as github:
            dispatch()
        self.assertEqual(github.call_args_list[0].args, (endpoint,))
        self.assertEqual([item["title"] for item in q.load()["items"]], [f"resend ticket:{REPO}#1499:a2"])

    def test_progress_after_snapshot_prevents_recovery(self):
        self.seed()
        q = self.make_dispatcher()
        self.head = "a" * 40
        self.finished["status"] = "waiting"
        self.build_prs = [{"number": 1, "body": "Refs #1501"}]
        self.sup.dispatch(q)
        self.assertEqual(q.load()["gatedHeads"], self.state["gatedHeads"])
        self.assertEqual({item["args"]["threadId"] for item in q.load()["items"]},
                         {f"builder-{n}" for n in (1489, 1499, 1506)})

    def test_bad_queue_or_missing_journal_act_on_nothing(self):
        self.seed()
        good = self.queue.read_text()
        self.queue.write_text('{"items": []')
        self.assertEqual(self.dispatch_pass(), [])
        self.assertIn("supervisor skipped", self.logs[-1])
        self.queue.write_text(json.dumps({**self.state, "scopeHeads": {gate(1490): "invalid"}}))
        self.assertEqual(self.dispatch_pass(), [])
        self.assertIn("invalid queue shape", self.logs[-1])
        self.queue.write_text(good)
        self.journal.unlink()
        self.assertEqual(self.dispatch_pass(), [])
        self.assertIn("journal missing or unreadable", self.logs[-1])
        self.assertEqual(self.calls, [])

    def test_one_failed_action_leaves_other_actions_and_retries_only_the_failure(self):
        self.seed()
        real = self.recover

        def fail_one(action, key, row, queue):
            if key == gate(1490):
                raise OSError("scope send failed")
            return real(action, key, row, queue)

        with patch.object(self, "recover", side_effect=fail_one):
            self.assertEqual(len(self.dispatch_pass()), 6)
        self.assertIn("scope send failed", self.logs[-1])
        self.assertEqual(self.dispatch_pass(), [{"action": "scope_to_builder", "key": gate(1490)}])
        self.assertEqual(self.dispatch_pass(), [])

    def test_limit_is_learned_from_each_task_types_completed_gaps(self):
        self.seed()
        rows = [json.loads(line) for line in self.journal.read_text().splitlines()]
        self.assertEqual(self.sup.learned_stuck_limit(rows, "build"), 1096)
        self.assertEqual(self.sup.learned_stuck_limit(rows, "gate"), 123)
        self.assertEqual(self.sup.learned_stuck_limit(rows, "fix"), float("inf"))

    def test_started_without_a_receipt_relaunches_after_learned_gap(self):
        self.seed()
        self.append("12:27:34", "ticket_started", ticket=1499, attempt=2, kind="build")
        q = self.make_dispatcher()
        for number in (1489, 1499):
            del self.receipts[f"ticket:{REPO}#{number}:a1"]
        (self.root / "dispatch-receipts.json").write_text(json.dumps(self.receipts))
        with patch.object(q, "builder_thread_for_issue", return_value="builder-1489") as find, patch.object(
            q, "thread_status_or_none", return_value="completed"
        ):
            self.sup.dispatch(q)
            self.sup.dispatch(q)
        find.assert_called_once_with(REPO, 1489)
        titles = [item["title"] for item in q.load()["items"]]
        self.assertIn(f"relaunch ticket:{REPO}#1489:a1", titles)
        self.assertFalse(any("#1499:" in title for title in titles))

    def test_fix_without_a_new_head_is_resent_to_the_same_thread(self):
        self.seed()
        head = HEADS[1490]
        self.append("12:01:00", "scope_checked", pr=1490, head=head, kind="gate", data={"refused": 0})
        self.append("12:03:00", "fix_sent", pr=1490, head=head, kind="fix", thread="builder-1488", item=19770)
        self.state["scopeHeads"] = {}
        self.queue.write_text(json.dumps(self.state))
        q = self.make_dispatcher()
        self.sup.dispatch(q)
        self.assertFalse(any(item["args"].get("threadId") == "builder-1488" for item in q.load()["items"]))
        self.append("12:04:00", "launched", repo=None, actor="coordq", item=19770)
        self.issue_labels = ["stage:hold"]
        self.sup.dispatch(q)
        self.assertFalse(any(item["args"].get("threadId") == "builder-1488" for item in q.load()["items"]))
        self.issue_labels = ["stage:started"]
        self.sup.dispatch(q)
        self.sup.dispatch(q)
        titles = [item["title"] for item in q.load()["items"] if item["args"].get("threadId") == "builder-1488"]
        self.assertEqual(titles, [f"resend fix:{REPO}#1490:{head}"])

    def test_recovery_skips_ascend_repos_even_when_configured(self):
        q = self.make_dispatcher()
        repos = {
            "digitized/Concerning": {"key": "NG"},
            "shyamsivakumar/action-underwriting-hub": {"key": "AU"},
            "shyamsivakumar/configured-ascend": {"key": "AX", "ascend": True, "merge": "manual"},
        }
        Path(q.TICKETS_CONFIG).write_text(json.dumps({"repos": repos}))
        for repo in repos:
            self.append("11:10:00", "ticket_started", repo=repo, ticket=1, attempt=1, kind="build")
        with patch.object(q, "gh_json") as github, patch.object(q, "cmd_start") as start:
            self.sup.dispatch(q)
        github.assert_not_called()
        start.assert_not_called()

    def test_late_drop_does_not_repeat_a_resend_of_the_same_attempt(self):
        self.seed()
        self.assertEqual(len(self.dispatch_pass()), 7)
        self.now = at("12:27:56")
        self.append("12:27:55", "dropped", ticket=1506, attempt=1, kind="build", item=19772)
        self.assertEqual(self.dispatch_pass(), [])

    def test_partial_merge_does_not_hide_a_later_attempt(self):
        self.seed()
        self.append("12:01:00", "partial_merged", pr=1460, ticket=1499, head="a" * 40)
        self.append("12:08:00", "ticket_started", ticket=1499, attempt=2, kind="build")
        self.assertIn({"action": "resend", "key": f"ticket:{REPO}#1499:a2"}, self.dispatch_pass())
