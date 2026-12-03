import argparse
import contextlib
import io
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from tests.test_check_proof import BIN, ROOT, load

OPN = "shyamsivakumar/openscan"
JAR = "shyamsivakumar/CineJar"
SCR = "shyamsivakumar/scrapers"
HEAD = "a" * 40


class IOSOneBuilderProof(unittest.TestCase):
    def setUp(self):
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        self.root = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        self.queue = self.root / "queue.json"
        self.ticket = load(BIN / "ticket", "ios_one_builder_ticket")
        self.lane = load(ROOT / "coordinator/overnight/lane_driver.py", "ios_one_builder_lane")
        self.cfg = self.ticket.load_config()
        self.t3_transport = self.ticket.t3_call
        self.cfg["template"] = []
        self.threads = []
        self.items = []
        self.launches = []
        self.issues = {}
        self.output = self.stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
        self.stack.enter_context(patch.multiple(
            self.ticket, CACHE_DIR=str(self.root / "cache"), QUEUE_DIR=str(self.root),
            load_config=lambda: self.cfg, fetch_issue=lambda repo, number: self.issues[repo, number],
            pull_guard_reasons=lambda *_: [], scope_overlap=lambda *_, **__: [],
            resolve_models=lambda *_: ({"id": "builder", "selection": {}}, {"id": "review"}),
            authed_login=lambda: "fixture", cluster_stamp=lambda *_: {"arm": None},
            assemble_brief=lambda *_: "fixture", default_branch=lambda _: "main",
            ticket_claim=lambda *_: {"data": {"claim_id": "fixture"}},
            post_comment=lambda *_: None, swap_stage=lambda *_: None,
            t3_call=self.read_threads, run=self.start_dispatch,
        ))
        self.stack.enter_context(patch.multiple(
            self.ticket.journal, emit=lambda *_, **__: None, open_attempt=lambda *_: None,
            end_attempt=lambda *_: None,
        ))
        self.stack.enter_context(patch.multiple(
            self.lane, CFG=self.cfg["repos"], QUEUE=str(self.queue), LANE_FLOOR=10,
            DRY=False, t3=self.read_threads, stall_receipts=lambda: {},
            pr_action_skip=lambda *_: ({}, None), send=self.fix_dispatch,
        ))

    def issue(self, repo, number, key):
        self.issues[repo, number] = {
            "number": number, "title": f"{key} · TestFlight prep", "state": "OPEN",
            "url": f"https://github.com/{repo}/issues/{number}", "body": "", "comments": [],
            "labels": [{"name": "stage:todo"}, {"name": "type:standard"}],
            "blockedBy": {"nodes": [], "totalCount": 0},
        }

    def live(self, repo, title, status="running", *, child=False):
        thread = {"threadId": f"fixture-{len(self.threads) + 1}", "title": title, "status": status,
                  "projectId": self.cfg["repos"][repo]["projectId"],
                  "relationshipToParent": "subagent" if child else None}
        self.threads.append(thread)
        return thread

    def read_threads(self, tool, args):
        if tool == "t3_thread_read":
            return {"thread": {"status": "completed", "model": "fixture-model"}}
        self.assertEqual(tool, "t3_thread_list")
        rows = [row for row in self.threads if row["status"] in args["statuses"]
                and (args.get("allProjects") or args.get("projectId") == row["projectId"])
                and args.get("titleContains", "") in row["title"]
                and (args.get("includeSubagents") or row["relationshipToParent"] != "subagent")]
        return {"threads": rows, "total": len(rows)}

    def enqueue(self, args):
        number = len(self.items) + 1
        self.launches.append(args["clientRequestId"])
        self.items.append({"id": number, "tool": "t3_thread_launch", "args": args})
        self.queue.write_text(json.dumps({"items": self.items}))
        return f"queued #{number}"

    def start_dispatch(self, command, timeout):
        return subprocess.CompletedProcess(command, 0, self.enqueue(json.loads(command[2])), "")

    def fix_dispatch(self, thread, message, title, ledger, key, *, repo, **kwargs):
        ledger[key] = self.enqueue({"projectId": self.cfg["repos"][repo]["projectId"],
                                    "taskType": "fix", "clientRequestId": key, "title": title})
        return ledger[key]

    def start(self, repo, number):
        self.ticket.cmd_start(argparse.Namespace(ref=f"{repo}#{number}", dry_run=False,
                                                print_brief=False, force_text_blockers=False, alongside=False))

    def refused(self, repo, number, why):
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr), self.assertRaises(SystemExit) as stopped:
            self.start(repo, number)
        self.assertEqual(stopped.exception.code, 2)
        self.assertIn(why, stderr.getvalue())

    def floor(self, *prs):
        fixes = {(repo, number): ("2026-12-03", HEAD, f"fix:{repo}#{number}:{HEAD}",
                                  "", "fix", f"{repo} #{number} gate findings", True)
                 for repo, number in prs}
        ledger = {}
        self.lane.top_up_fixes(ledger, fixes)
        return ledger

    def test_coordinator_thread_refuses_duplicate_even_in_another_project(self):
        self.issue(OPN, 30, "OPN-23")
        for child in (False, True):
            with self.subTest(child=child):
                live = self.live(SCR, "OPN-23 · TestFlight prep", child=child)
                self.refused(OPN, 30, live["threadId"])
                self.assertEqual(self.launches, [])
                self.threads.clear()

    def test_cross_project_builder_holds_slot_for_starts_and_floor(self):
        self.issue(OPN, 31, "OPN-24")
        for title in ("OPN-23 · TestFlight prep", f"OPN#30 gate findings {HEAD}",
                      f"Continue {OPN}#30: OPN-23 · TestFlight prep"):
            with self.subTest(title=title):
                self.live(SCR, title, child=True)
                self.refused(OPN, 31, "maxBuilders")
                self.assertEqual(self.floor((OPN, 32)), {})
                self.assertEqual(self.launches, [])
                self.threads.clear()

    def test_unrelated_child_does_not_use_a_builder_slot(self):
        self.issue(OPN, 31, "OPN-24")
        self.live(OPN, "Check the local SDK version", child=True)
        self.start(OPN, 31)
        self.assertEqual(self.launches, [f"ticket:{OPN}#31:a1"])

    def test_waiting_builder_uses_slot_until_it_completes(self):
        self.issue(OPN, 31, "OPN-24")
        waiting = self.live(OPN, "OPN-23 · TestFlight prep", status="waiting")
        self.refused(OPN, 31, "maxBuilders")
        waiting["status"] = "completed"
        self.start(OPN, 31)
        self.assertEqual(self.launches, [f"ticket:{OPN}#31:a1"])

    def test_non_ios_repo_has_no_limit_and_ticket_prefix_is_exact(self):
        self.issue(SCR, 42, "SCR-23")
        self.live(SCR, "SCR-230 · Existing builder")
        self.live(SCR, "SCR-24 · Existing builder")
        self.start(SCR, 42)
        self.assertEqual(self.launches, [f"ticket:{SCR}#42:a1"])

    def test_start_refuses_unreadable_thread_list(self):
        self.issue(OPN, 30, "OPN-23")
        for reply in (subprocess.TimeoutExpired("t3mcp", 30), {"threads": None},
                      {"threads": [], "total": 1}, {"threads": [{"threadId": None}]}):
            with self.subTest(reply=reply):
                failure = {"side_effect": reply} if isinstance(reply, Exception) else {"return_value": reply}
                with patch.object(self.ticket, "t3_call", **failure):
                    self.refused(OPN, 30, "cannot read live builder activity")
        self.assertEqual(self.launches, [])

    def test_uncapped_repo_refuses_missing_thread_title_or_total(self):
        self.issue(SCR, 42, "SCR-23")
        row = self.live(SCR, "SCR-23 · TestFlight prep")
        del row["title"]
        with patch.object(self.ticket, "t3_call", return_value={"threads": [row], "total": 1}):
            self.refused(SCR, 42, "cannot read live builder activity")
        malformed = subprocess.CompletedProcess(["t3mcp"], 0, json.dumps({"threads": [row]}), "")
        with patch.multiple(self.ticket, t3_call=self.t3_transport, run=lambda *_: malformed):
            self.refused(SCR, 42, "cannot read live builder activity")
        self.assertEqual(self.launches, [])

    def test_duplicate_on_later_page_refuses(self):
        self.issue(OPN, 30, "OPN-23")
        rows = [self.live(SCR, "SCR-1 · Other work"), self.live(OPN, "OPN-23 · Coordinator build")]
        with patch.object(self.ticket, "t3_call", side_effect=[
            {"threads": rows[:1], "nextCursor": 1, "total": 2},
            {"threads": rows[1:], "total": 2},
        ]) as read:
            self.refused(OPN, 30, "fixture-2")
        self.assertEqual(read.call_args.args[1]["cursor"], 1)

    def test_floor_counts_pending_launches_per_repo_and_excludes_reviews(self):
        self.live(OPN, "OPN-20 review #29 aaaaaaaa")
        self.live(OPN, "OPN prereview #29 aaaaaaaa")
        self.live(OPN, "OPN-20 review #29 aaaaaaaa vote 1")
        ledger = self.floor((OPN, 31), (OPN, 32), (JAR, 81))
        self.assertEqual(set(ledger), {f"fix:{OPN}#31:{HEAD}", f"fix:{JAR}#81:{HEAD}"})
        self.assertEqual(len(self.launches), 2)

    def test_resend_waits_for_other_fixer(self):
        active = self.live(SCR, f"OPN#31 gate findings {HEAD}", child=True)
        key = f"fix:{OPN}#32:{HEAD}"
        ledger, receipts = {}, {key: "prior-fixer"}

        def resend():
            return self.lane.retry_idle_fixer(OPN, 32, HEAD, "fix", ledger, key, receipts)

        self.assertIn("maxBuilders", resend())
        self.assertEqual(ledger, {})
        active["status"] = "completed"
        self.assertIn("queued #1", resend())
        self.assertEqual(self.launches, [f"continue:{OPN}#32:{HEAD}:resend"])

    def test_floor_cannot_take_slot_while_ticket_start_is_enqueuing(self):
        self.issue(OPN, 30, "OPN-23")

        def interleave(command, timeout):
            self.assertEqual(self.floor((OPN, 31)), {})
            return self.start_dispatch(command, timeout)

        with patch.object(self.ticket, "run", side_effect=interleave):
            self.start(OPN, 30)
        self.assertEqual(self.launches, [f"ticket:{OPN}#30:a1"])
        self.assertEqual(self.floor((OPN, 31)), {})

    def test_unlisted_launch_after_enqueue_keeps_the_slot(self):
        self.issue(OPN, 31, "OPN-24")
        request = f"ticket:{OPN}#30:a1"
        attempt = {"fields": {"repo": OPN, "item": 1, "kind": "build"}, "thread": "not-listed-yet"}
        self.queue.write_text(json.dumps({"items": [], "launchAttempts": {request: attempt}}))
        self.refused(OPN, 31, "maxBuilders")
        attempt["outcome"] = "completed"
        self.queue.write_text(json.dumps({"items": [], "launchAttempts": {request: attempt}}))
        self.start(OPN, 31)
        self.assertEqual(self.launches, [f"ticket:{OPN}#31:a1"])


    def test_only_the_four_ios_repositories_have_one_slot(self):
        limits = {repo: settings["maxBuilders"] for repo, settings in self.cfg["repos"].items()
                  if "maxBuilders" in settings}
        self.assertEqual(limits, {OPN: 1, JAR: 1, "shyamsivakumar/catalouge": 1, "shyamsivakumar/tunerise": 1})

    def test_pending_and_reserved_continuations_count(self):
        self.issue(OPN, 31, "OPN-24")
        send = {"id": 1, "tool": "t3_thread_send", "args": {"threadId": "old-builder"}, "claim": [OPN]}
        started = {"id": 1, "title": f"OPN#32 continue {HEAD}", "thread": "old-builder"}
        for queue in ({"items": [send]}, {"items": [], "started": [started], "reserved": {"1": 1}}):
            with self.subTest(queue=queue):
                self.queue.write_text(json.dumps(queue))
                self.refused(OPN, 31, "maxBuilders")
                self.assertEqual(self.launches, [])

    def test_configured_limit_above_one(self):
        self.cfg["repos"][OPN]["maxBuilders"] = 2
        self.issue(OPN, 31, "OPN-24")
        self.issue(OPN, 32, "OPN-25")
        self.live(OPN, "OPN-23 · Review permission copy")
        self.start(OPN, 31)
        self.refused(OPN, 32, "maxBuilders=2")
        self.assertEqual(self.launches, [f"ticket:{OPN}#31:a1"])


if __name__ == "__main__":
    unittest.main()
