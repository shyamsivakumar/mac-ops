import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from tests.test_lane_snapshot_tolerance import load_lane


REPO = "shyamsivakumar/alpha-agent"
SRW = "shyamsivakumar/strategy-replay-workbench"
HEAD = "a" * 40
MODELS = [{"id": name, "selection": {"instanceId": "fixture", "model": name}, "maxConcurrent": 5}
          for name in ("fixer-a", "fixer-b")]


class LaneResendAndFloorProof(unittest.TestCase):
    def replace(self, target, name, **kwargs):
        mock = patch.object(target, name, **kwargs)
        self.addCleanup(mock.stop)
        return mock.start()

    def setUp(self):
        self.lane = lane = load_lane()
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.temp_dir = Path(temp.name)
        self.queue = self.temp_dir / "queue.json"
        self.queue.write_text('{"items": []}')
        self.decisions = self.temp_dir / "decisions.json"
        self.decisions.write_text('{"items": []}')
        self.owner_board = self.temp_dir / "mac-ops-owner.json"
        self.prs, self.launches, self.receipts, self.threads = {}, [], {}, {}
        self.ledger = {}
        self.page = {"threads": [], "total": 0}
        self.snapshot = {"repos": {}, "tickets": []}
        self.replace(lane, "QUEUE", new=str(self.queue))
        self.replace(lane, "DECISIONS_PATH", new=str(self.decisions))
        self.replace(lane, "CFG", new={REPO: {"key": "AT", "projectId": "alpha"},
                                      SRW: {"key": "SRW", "projectId": "srw"}})
        self.replace(lane, "LANE_REPOS", new=[REPO, SRW])
        self.replace(lane, "MERGE_REPOS", new=[])
        self.replace(lane, "SNAPSHOT", new=self.snapshot)
        self.replace(lane, "open_prs", side_effect=lambda repo: self.prs.get(repo, {}))
        self.replace(lane, "builder_thread", return_value=("", ""))
        self.replace(lane, "branch_on_origin", return_value=True)
        self.replace(lane, "gate_verdict", return_value=("FAIL", None, "Major: fix fixture\nVERDICT: FAIL"))
        self.replace(lane, "fail_size", return_value="ok")
        self.real_prereview_findings = lane.prereview_findings
        self.replace(lane, "prereview_findings", return_value=None)
        self.replace(lane, "stall_receipts", side_effect=self.receipts.copy)
        self.replace(lane, "run", side_effect=self.queue_start)
        self.replace(lane, "t3", side_effect=self.thread_read)
        self.events = self.replace(lane.journal, "emit")
        self.replace(lane.model_list, "in_order", return_value=MODELS)
        self.blocked = self.replace(lane.model_list, "blocked_identities", return_value=set())
        for name in ("watchdog", "drift_ff", "settle_merged_prs", "settle_idle_completed", "busy",
                     "recover_dead_runs", "check_experiments", "check_verify_fixes", "stall_markers", "start_next", "unstick"):
            self.replace(lane, name, return_value={} if name == "stall_markers" else "")
        self.replace(lane, "board_snapshot", return_value=self.snapshot)

    def board_items(self, path):
        return json.loads(path.read_text())["items"] if path.exists() else []

    def pr(self, number, repo=REPO, age=1, **fields):
        row = {"number": number, "state": "OPEN", "isDraft": False, "headRefOid": HEAD,
               "headRefName": f"fixture/{number}", "baseRefName": "main", "mergeable": "MERGEABLE",
               "createdAt": f"2026-12-{age:02d}T00:00:00Z", "body": f"Builder check: PASS {HEAD}", **fields}
        self.prs.setdefault(repo, {})[number] = row
        self.snapshot["repos"][repo] = {"prs": list(self.prs[repo].values()), "issues": []}
        return row

    def queue_start(self, command, **kwargs):
        self.assertEqual(command[:2], [self.lane.COORDQ, "start"])
        self.launches.append(json.loads(command[2]))
        return f"queued #{len(self.launches)}"

    def thread_read(self, tool, args):
        if tool == "t3_thread_list":
            if args.get("projectId"):
                return {"threads": []}
            self.assertTrue(args["allProjects"])
            self.assertFalse(args["includeSubagents"])
            return self.page
        self.assertEqual(tool, "t3_thread_read")
        return {"thread": self.threads[args["threadId"]]}

    def launched(self, launch, thread_id, status):
        self.receipts[launch["clientRequestId"]] = thread_id
        self.receipts[f"model:{thread_id}"] = launch["modelSelection"]
        self.threads[thread_id] = {"threadId": thread_id, "status": status, **launch["modelSelection"]}

    def run_pass(self):
        with redirect_stdout(io.StringIO()) as output:
            self.lane.run_pass(self.ledger)
        return output.getvalue()

    def test_same_head_resends_once_then_raises_owner_card(self):
        self.pr(20)
        self.lane.act_on_pr(REPO, 20, self.ledger)
        original = self.launches[0]
        self.launched(original, "original", "completed")
        self.ledger[f"continue:{REPO}#20:{HEAD}"] = "started #40"
        self.lane.act_on_pr(REPO, 20, self.ledger)
        retry = self.launches[1]
        self.assertEqual(retry["modelSelection"]["model"], "fixer-b")
        self.assertEqual(retry["workspaceStrategy"]["baseRef"], "origin/fixture/20")
        self.assertIn("Major: fix fixture", retry["message"])
        self.lane.act_on_pr(REPO, 20, self.ledger)
        self.launched(retry, "retry", "running")
        self.lane.act_on_pr(REPO, 20, self.ledger)
        self.assertEqual(self.board_items(self.owner_board), [])
        self.threads["retry"]["status"] = "interrupted"
        for _ in range(2):
            self.lane.act_on_pr(REPO, 20, self.ledger)
        self.assertEqual(len(self.launches), 2)
        self.assertEqual(self.board_items(self.decisions), [])
        card, = self.board_items(self.owner_board)
        self.assertEqual(card["id"], "lane-fix-idle-AT-20")
        self.assertEqual(card["owner"], self.lane.alarms.OWNER_SESSION)
        self.assertIn(HEAD[:8], card["title"])
        self.assertEqual([e.args[0] for e in self.events.call_args_list if e.args[1] == "lane"],
                         ["fix_sent", "fix_resent", "fix_idle"])

    def test_retry_waits_for_a_different_model_and_a_queued_continuation(self):
        self.pr(20)
        self.lane.act_on_pr(REPO, 20, self.ledger)
        self.launched(self.launches[0], "original", "failed")
        self.ledger[f"continue:{REPO}#20:{HEAD}"] = "queued #40"
        self.queue.write_text('{"items": [{"id": 40}]}')
        self.assertIn("continuation is still queued", self.lane.act_on_pr(REPO, 20, self.ledger))
        self.queue.write_text('{"items": []}')
        self.blocked.return_value = {"fixture:fixer-b"}
        self.assertIn("no eligible fix model", self.lane.act_on_pr(REPO, 20, self.ledger))
        self.assertEqual(len(self.launches), 1)
        self.blocked.return_value = set()
        self.lane.act_on_pr(REPO, 20, self.ledger)
        self.assertEqual(len(self.launches), 2)

    def test_floor_dispatches_five_oldest_first_with_three_live_builds(self):
        self.pr(2, age=5)
        self.pr(9, age=2, mergeable="CONFLICTING")
        self.pr(3, age=4)
        self.pr(7, repo=SRW, age=3)
        self.pr(12, age=1)
        self.page = {"total": 4, "threads": [{"threadId": str(n), "model": "fixer-a",
                                             "providerInstanceId": "fixture"} for n in range(4)]}
        self.receipts[f"gate:{REPO}#22:{HEAD}"] = "3"
        self.run_pass()
        self.assertEqual([job["workspaceStrategy"]["baseRef"] for job in self.launches],
                         [f"origin/fixture/{n}" for n in (12, 9, 7, 3, 2)])
        self.events.assert_any_call("floor_topup", "lane", live=3, queued=0, dispatched=5, floor=10)
        self.assertTrue(all(job["taskType"] == "fix" for job in self.launches))

    def test_floor_respects_queue_and_model_caps(self):
        for n in range(20, 28):
            self.pr(n)
        self.page = {"total": 5, "threads": [{"threadId": str(n), "model": "fixer-a",
                                             "providerInstanceId": "fixture"} for n in range(5)]}
        self.queue.write_text(json.dumps({"items": [{"id": n, "tool": "t3_thread_launch", "args": {"taskType": "fix",
                         "modelSelection": MODELS[1]["selection"]}} for n in range(2)]}))
        self.run_pass()
        self.assertEqual([job["modelSelection"]["model"] for job in self.launches], ["fixer-b"] * 3)
        self.events.assert_any_call("floor_topup", "lane", live=5, queued=2, dispatched=3, floor=10)

    def test_bad_live_counts_skip_topup(self):
        self.pr(20, repo=SRW)
        self.page = {"threads": [], "total": None}
        self.assertIn("FLOOR TOPUP skipped: cannot read live counts", self.run_pass())
        self.assertEqual(self.launches, [])

    def test_regular_fixes_continue_when_the_floor_is_occupied_or_unreadable(self):
        self.pr(20)
        self.pr(21, repo=SRW)
        self.page = {"total": 9, "threads": [{"threadId": str(n)} for n in range(9)]}
        self.queue.write_text(json.dumps({"items": [], "reserved": {"42": 1},
                                         "reservedThreads": {"42": "launch:not-in-thread-list"}}))
        self.run_pass()
        self.assertEqual([job["projectId"] for job in self.launches], ["alpha"])
        self.assertNotIn("floor_topup", [call.args[0] for call in self.events.call_args_list])
        self.launched(self.launches[0], "original", "completed")
        self.page = None
        self.run_pass()
        self.assertEqual([job["modelSelection"]["model"] for job in self.launches], ["fixer-a", "fixer-b"])

    def test_receipt_only_original_and_dropped_replacement(self):
        self.pr(20)
        self.launched({"clientRequestId": f"fix:{REPO}#20:{HEAD}", "modelSelection": MODELS[0]["selection"]},
                      "external-fixer", "running")
        self.lane.act_on_pr(REPO, 20, self.ledger)
        self.assertEqual(self.launches, [])
        self.threads["external-fixer"]["status"] = "failed"
        self.lane.act_on_pr(REPO, 20, self.ledger)
        self.queue.write_text('{"items": [], "failed": [{"id": 1}]}')
        for _ in range(2):
            self.lane.act_on_pr(REPO, 20, self.ledger)
        self.assertEqual(self.board_items(self.decisions), [])
        card, = self.board_items(self.owner_board)
        self.assertEqual(card["id"], "lane-fix-idle-AT-20")
        self.assertEqual(card["owner"], self.lane.alarms.OWNER_SESSION)
        self.assertEqual(len(self.launches), 1)

    def test_cleared_conflict_on_same_head_is_skipped(self):
        pr = self.pr(20, mergeable="CONFLICTING")

        def list_after_resolution(tool, args):
            pr["mergeable"] = "MERGEABLE"
            return self.thread_read(tool, args)

        self.lane.t3.side_effect = list_after_resolution
        self.assertIn("PR check already passed", self.run_pass())
        self.assertEqual(self.launches, [])

    def test_review_threads_without_receipts_do_not_consume_the_floor(self):
        self.pr(21, repo=SRW)
        self.page = {"threads": [{"threadId": str(n), "title": f"Gate review {n}"} for n in range(10)], "total": 10}
        self.run_pass()
        self.events.assert_any_call("floor_topup", "lane", live=0, queued=0, dispatched=1, floor=10)

    def test_amp_resend_excludes_original_route_and_effective_model(self):
        self.pr(20)
        route = {"id": "router", "selection": {"instanceId": "router", "model": "task/standard"}}
        self.lane.model_list.in_order.return_value = [route]
        self.replace(self.lane.orb_bridge, "amp_model", return_value=("morph/fixer-a", None))
        self.launched({"clientRequestId": f"fix:{REPO}#20:{HEAD}", "modelSelection": route["selection"]},
                      "T-original", "completed")
        self.threads["T-original"]["model"] = "morph/fixer-a"
        self.assertIn("no eligible fix model", self.lane.act_on_pr(REPO, 20, self.ledger))
        self.assertEqual(self.launches, [])

    def test_head_change_before_dispatch_skips_stale_work(self):
        pr = self.pr(20)

        def list_after_push(tool, args):
            pr["headRefOid"] = "b" * 40
            return self.thread_read(tool, args)

        self.lane.t3.side_effect = list_after_push
        self.assertIn("PR head or draft status changed", self.run_pass())
        self.assertEqual(self.launches, [])

    def test_repo_access_failure_skips_fixer_and_alerts_owner_once_per_head(self):
        cases = (
            f"Critical: gh pr diff 20 -R {REPO} failed with HTTP 403\nVERDICT: FAIL",
            "Critical: gh pr diff 20\nHTTP 403\nVERDICT: FAIL",
            "Critical: gh: Bad credentials (HTTP 401)\nVERDICT: FAIL",
            f"Critical: gh api repos/{REPO}/pulls/20 returned 404\nVERDICT: FAIL",
            "Critical: cannot read the repository diff\nVERDICT: FAIL",
            "Critical: remote: Repository not found.\nVERDICT: FAIL",
            "Critical: fatal: could not read Username for 'https://github.com'\nVERDICT: FAIL",
            "Critical: Permission denied on the repo origin\nVERDICT: FAIL",
            "gh: Could not resolve to a Repository with the name org/proj\nVERDICT: FAIL",
            "GraphQL: Could not resolve to a Repository with the name 'org/proj'\nVERDICT: FAIL",
        )
        for report in cases:
            with self.subTest(report=report.splitlines()[0]):
                self.pr(20)
                self.ledger.clear()
                self.launches.clear()
                self.events.reset_mock()
                self.owner_board.unlink(missing_ok=True)
                self.lane.gate_verdict.return_value = ("FAIL", None, report)
                first = self.lane.act_on_pr(REPO, 20, self.ledger)
                second = self.lane.act_on_pr(REPO, 20, self.ledger)
                self.assertIn("blocked by GitHub repo-access failure", first)
                self.assertIn("blocked by GitHub repo-access failure", second)
                self.assertEqual(self.launches, [])
                self.assertEqual(self.board_items(self.decisions), [])
                card, = self.board_items(self.owner_board)
                self.assertEqual(card["id"], "lane-repo-access-AT-20")
                self.assertEqual(card["owner"], self.lane.alarms.OWNER_SESSION)
                blocked = [e for e in self.events.call_args_list if e.args[0] == "repo_access_blocked"]
                self.assertEqual(len(blocked), 1)

    def test_code_finding_mentioning_http_403_or_404_still_spawns_fixer(self):
        import lane_fix
        self.assertIsNone(lane_fix._repo_access_failure("gh pr diff 403 succeeded"))
        self.assertIsNone(lane_fix._repo_access_failure("Major: handler mishandles repository not found"))
        cases = (
            "Major: src/api/handler.py returns 404 instead of 403 when missing.\nVERDICT: FAIL",
            "Major: GitHub webhook handler returns 404 on valid input\nVERDICT: FAIL",
            "Critical: gh pr diff 20 timed out\nVERDICT: FAIL",
            "Critical: could not fetch the PR because the connection timed out\nVERDICT: FAIL",
            "Major: coordinator/bin/coordq:1148 drops the review when gh api returns HTTP 403 instead of retrying.\nVERDICT: FAIL",
            "gh pr diff 403 succeeded\nVERDICT: FAIL",
            "Major: handler mishandles repository not found\nVERDICT: FAIL",
        )
        for report in cases:
            with self.subTest(report=report.splitlines()[0]):
                self.pr(20)
                self.ledger.clear()
                self.launches.clear()
                self.owner_board.unlink(missing_ok=True)
                self.lane.gate_verdict.return_value = ("FAIL", None, report)
                result = self.lane.act_on_pr(REPO, 20, self.ledger)
                self.assertIn("queued #1", result)
                self.assertEqual(len(self.launches), 1)
                self.assertEqual(self.board_items(self.owner_board), [])

    def test_repo_access_owner_alert_failure_is_distinct_and_retries(self):
        self.pr(20)
        self.lane.gate_verdict.return_value = ("FAIL", None, "Critical: gh: Bad credentials (HTTP 401)\nVERDICT: FAIL")
        real_publish = self.lane.publish_decision
        statuses = iter(["failed"])
        with patch.object(self.lane, "publish_decision",
                          side_effect=lambda item, **kw: next(statuses, None) or real_publish(item, **kw)):
            first = self.lane.act_on_pr(REPO, 20, self.ledger)
            self.assertIn("owner alert failed", first)
            self.assertEqual(self.launches, [])
            self.assertNotIn(f"repo-access:{REPO}#20", self.ledger)
            failed_ev = [e for e in self.events.call_args_list if e.args[0] == "repo_access_alert_failed"]
            self.assertEqual(len(failed_ev), 1)
            self.assertEqual(self.board_items(self.owner_board), [])
            second = self.lane.act_on_pr(REPO, 20, self.ledger)
        self.assertIn("blocked by GitHub repo-access failure", second)
        self.assertNotIn("owner alert failed", second)
        self.assertEqual(self.ledger[f"repo-access:{REPO}#20"], HEAD)
        card, = self.board_items(self.owner_board)
        self.assertEqual(card["id"], "lane-repo-access-AT-20")

    def test_repo_access_recovery_clears_stale_owner_card_and_ledger(self):
        import lane_fix
        self.pr(20)
        self.lane.gate_verdict.return_value = ("FAIL", None, "Critical: gh pr diff 20\nHTTP 403\nVERDICT: FAIL")
        self.assertIn("blocked by GitHub repo-access failure", self.lane.act_on_pr(REPO, 20, self.ledger))
        self.assertEqual([c["id"] for c in self.board_items(self.owner_board)], ["lane-repo-access-AT-20"])
        self.assertEqual(self.ledger[f"repo-access:{REPO}#20"], HEAD)
        for empty_reply in ("", "   \n", None, 123, {}):
            with self.subTest(empty_reply=repr(empty_reply)):
                self.assertIsNone(lane_fix._block_repo_access(
                    REPO, 20, HEAD, empty_reply, self.ledger, self.lane.publish_decision,
                    self.lane.withdraw_decision, self.lane.CFG, False, self.lane.journal_event,
                ))
                self.assertEqual([c["id"] for c in self.board_items(self.owner_board)], ["lane-repo-access-AT-20"])
                self.assertEqual(self.ledger[f"repo-access:{REPO}#20"], HEAD)
        self.lane.gate_verdict.return_value = ("FAIL", None, "Major: fix null check in parser.py\nVERDICT: FAIL")
        result = self.lane.act_on_pr(REPO, 20, self.ledger)
        self.assertIn("queued #1", result)
        self.assertEqual(len(self.launches), 1)
        self.assertEqual(self.board_items(self.owner_board), [])
        self.assertNotIn(f"repo-access:{REPO}#20", self.ledger)
        self.ledger.clear()
        self.lane.gate_verdict.return_value = ("FAIL", None, "Critical: gh pr diff 20\nHTTP 403\nVERDICT: FAIL")
        self.lane.act_on_pr(REPO, 20, self.ledger)
        self.assertEqual([c["id"] for c in self.board_items(self.owner_board)], ["lane-repo-access-AT-20"])
        self.ledger[f"roundcap:{REPO}#20"] = {"repo": REPO, "pr": 20, "head": HEAD}
        for bad_snap in (None, {}, {"repos": None}, {"repos": {REPO: {}}}, {"repos": {REPO: {"prs": None}}}):
            self.lane.prune_round_caps(bad_snap, self.ledger)
            self.assertIn(f"repo-access:{REPO}#20", self.ledger)
            self.assertIn(f"roundcap:{REPO}#20", self.ledger)
        for foreign_pass in (
            f"journal-verdict:T-gate:{HEAD}:PASS",
            f"merge-pass:{REPO}#99:{HEAD}:T-gate",
            f"merge-pass:{SRW}#20:{HEAD}:T-gate",
            f"merge-pass:{REPO}#20:{'b' * 40}:T-gate",
        ):
            self.ledger[foreign_pass] = True
            self.lane.prune_round_caps(self.lane.SNAPSHOT, self.ledger)
            self.assertEqual([c["id"] for c in self.board_items(self.owner_board)], ["lane-repo-access-AT-20"])
            self.assertIn(f"repo-access:{REPO}#20", self.ledger)
        for non_pass in ("FAIL", "SPLIT", "skip #20: draft"):
            self.ledger[f"merge-pass:{REPO}#20:{HEAD}:T-gate"] = non_pass
            self.lane.prune_round_caps(self.lane.SNAPSHOT, self.ledger)
            self.assertEqual([c["id"] for c in self.board_items(self.owner_board)], ["lane-repo-access-AT-20"])
            self.assertIn(f"repo-access:{REPO}#20", self.ledger)
        self.ledger[f"merge-pass:{REPO}#20:{HEAD}:T-gate"] = "done"
        self.lane.prune_round_caps(self.lane.SNAPSHOT, self.ledger)
        self.assertEqual(self.board_items(self.owner_board), [])
        self.assertNotIn(f"repo-access:{REPO}#20", self.ledger)

    def test_prereview_findings_verdict_retryable_clear_and_malformed_receipts(self):
        self.pr(20)
        self.lane.gate_verdict.return_value = ("FAIL", None, "gh: Could not resolve to a Repository with the name org/proj\nVERDICT: FAIL")
        self.assertIn("blocked by GitHub repo-access failure", self.lane.act_on_pr(REPO, 20, self.ledger))
        self.assertEqual([c["id"] for c in self.board_items(self.owner_board)], ["lane-repo-access-AT-20"])
        receipts_path = self.temp_dir / "receipts.json"
        sent = f"prereview-fix:{REPO}#20:{HEAD}"
        pr_key = f"prereview:{REPO}#20:{HEAD}"
        with patch.object(self.lane, "RECEIPTS", str(receipts_path)), \
             patch.object(self.lane, "gate_in_flight", return_value=False):
            receipts_path.write_text("{not valid json")
            self.assertIsNone(self.real_prereview_findings(REPO, 20, HEAD, "", "builder", "proof", self.ledger))
            with patch.object(self.lane, "RECEIPTS", str(self.temp_dir)):
                self.assertIsNone(self.real_prereview_findings(REPO, 20, HEAD, "", "builder", "proof", self.ledger))
            receipts_path.write_text(json.dumps({pr_key: "T-pre"}))
            for mixed in (
                "PREREVIEW: CLEAN\n1. bug\nPREREVIEW: FINDINGS",
                "PREREVIEW: FINDINGS\nPREREVIEW: CLEAN",
                "PREREVIEW: CLEAN\nstill broken",
            ):
                self.ledger.pop(sent, None)
                with patch.object(self.lane, "last_reply", return_value=mixed):
                    self.assertIsNone(self.real_prereview_findings(REPO, 20, HEAD, "", "builder", "proof", self.ledger))
                self.assertEqual([c["id"] for c in self.board_items(self.owner_board)], ["lane-repo-access-AT-20"])
                self.assertIn(f"repo-access:{REPO}#20", self.ledger)
            self.ledger.pop(sent, None)
            real_withdraw = self.lane.withdraw_decision
            outcomes = iter(["failed"])
            with patch.object(self.lane, "last_reply", return_value="Looks good.\nPREREVIEW: CLEAN"), \
                 patch.object(self.lane, "withdraw_decision",
                              side_effect=lambda card_id: next(outcomes, None) or real_withdraw(card_id)):
                self.assertIsNone(self.real_prereview_findings(REPO, 20, HEAD, "", "builder", "proof", self.ledger))
                self.assertNotIn(sent, self.ledger)
                self.assertIn(f"repo-access:{REPO}#20", self.ledger)
                self.assertEqual([c["id"] for c in self.board_items(self.owner_board)], ["lane-repo-access-AT-20"])
                self.assertIsNone(self.real_prereview_findings(REPO, 20, HEAD, "", "builder", "proof", self.ledger))
            self.assertEqual(self.ledger[sent], "clean")
            self.assertNotIn(f"repo-access:{REPO}#20", self.ledger)
            self.assertEqual(self.board_items(self.owner_board), [])

    def test_repo_access_and_prereview_edge_cases(self):
        self.pr(20)
        for non_block in (
            f"Critical: gh api repos/{SRW}/pulls/20 returned 404\nVERDICT: FAIL",
            f"Critical: gh api repos/{REPO}/pulls/20 returned HTTP 403\nAPI rate limit exceeded\nVERDICT: FAIL",
            f"Critical: gh pr diff 20 -R {REPO} returned HTTP 429 Too Many Requests\nVERDICT: FAIL",
        ):
            self.ledger.clear()
            self.launches.clear()
            self.lane.gate_verdict.return_value = ("FAIL", None, non_block)
            self.assertIn("queued #1", self.lane.act_on_pr(REPO, 20, self.ledger))
            self.assertEqual(self.board_items(self.owner_board), [])
        self.ledger[f"repo-access:{REPO}#20"] = HEAD
        self.ledger[f"roundcap:{REPO}#20"] = {"repo": REPO, "pr": 20, "head": HEAD}
        for bad_prs in ([{}], [{"number": "20"}], [{"number": True}], [{"number": n} for n in range(200)]):
            self.lane.prune_round_caps({"repos": {REPO: {"prs": bad_prs}}}, self.ledger)
            self.assertIn(f"repo-access:{REPO}#20", self.ledger)
            self.assertIn(f"roundcap:{REPO}#20", self.ledger)
        self.lane.retry_idle_fixer(REPO, 20, HEAD, "generic reminder", self.ledger, f"fix:{REPO}#20:{HEAD}", {})
        self.assertIn(f"repo-access:{REPO}#20", self.ledger)
        receipts_path = self.temp_dir / "receipts.json"
        pr_key = f"prereview:{REPO}#20:{HEAD}"
        with patch.object(self.lane, "RECEIPTS", str(receipts_path)), \
             patch.object(self.lane, "gate_in_flight", return_value=False):
            for payload in ("[]", json.dumps({pr_key: 123})):
                self.ledger.pop(f"prereview-fix:{REPO}#20:{HEAD}", None)
                self.events.reset_mock()
                receipts_path.write_text(payload)
                self.assertIsNone(self.real_prereview_findings(REPO, 20, HEAD, "", "builder", "proof", self.ledger))
                self.assertTrue(any(e.args[0] == "prereview_skipped" for e in self.events.call_args_list))
            receipts_path.write_text(json.dumps({pr_key: "T-pre"}))
            self.ledger.pop(f"prereview-fix:{REPO}#20:{HEAD}", None)
            self.events.reset_mock()
            with patch.object(self.lane, "last_reply", return_value="PREREVIEW: FINDINGS"):
                self.assertIsNone(self.real_prereview_findings(REPO, 20, HEAD, "", "builder", "proof", self.ledger))
            self.assertTrue(any(e.args[0] == "prereview_skipped" for e in self.events.call_args_list))
            self.ledger.pop(f"prereview-fix:{REPO}#20:{HEAD}", None)
            self.ledger.pop(f"repo-access:{REPO}#20", None)
            long_reply = f"Critical: gh pr diff 20 -R {REPO} failed with HTTP 403\n" + ("x" * 7000) + "\nPREREVIEW: FINDINGS"
            with patch.object(self.lane, "last_reply", return_value=long_reply):
                blocked = self.real_prereview_findings(REPO, 20, HEAD, "", "builder", "proof", self.ledger)
            self.assertIn("blocked by GitHub repo-access failure", blocked)

    def test_mixed_gate_report_keeps_fixer_eligible(self):
        import runpy
        from unittest.mock import Mock
        ns = runpy.run_path(str(Path(__file__).resolve().parents[1] / "coordinator/overnight/lane_fix.py"))
        block, classify = ns["_block_repo_access"], ns["_repo_access_failure"]
        md_access = "### Major — repository access\ngh: HTTP 403"
        self.assertTrue(classify(md_access))
        self.assertTrue(classify("Critical: https://api.github.com:443 returned HTTP 403"))
        mixed_reports = (
            "Major: coordinator/overnight/lane_fix.py:80 drops queued work.\nMinor: gh pr diff failed with HTTP 403\nVERDICT: FAIL",
            "Critical: gh pr diff 20\nHTTP 403\nMajor: drops queued work on retry.\nVERDICT: FAIL",
            "**F1 · Major** — drops queued work.\n**F2 · Minor** — gh pr diff failed with HTTP 403\nVERDICT: FAIL",
            md_access + "\n### Major — heavy.py:42\nThe queue loses its pending job.\nPREREVIEW: FINDINGS",
            md_access + "\n### Major — queue loss\nThe queue loses its pending job.\nPREREVIEW: FINDINGS",
            "gh: HTTP 403\nheavy.py:42 drops the pending job.\nVERDICT: FAIL",
            '{"verdict":"FAIL","findings":[{"severity":"major","text":"drops queued work"},{"severity":"minor","text":"gh pr diff failed with HTTP 403"}]}\nVERDICT: FAIL',
        )
        for report in mixed_reports:
            with self.subTest(report=report.splitlines()[0]):
                self.assertIsNone(block("org/repo", 20, "a" * 40, report, {}, Mock(return_value="wrote"), Mock(), {"org/repo": {"key": "MO"}}, False, Mock()))
                self.pr(20)
                self.ledger.clear()
                self.launches.clear()
                self.owner_board.unlink(missing_ok=True)
                self.lane.gate_verdict.return_value = ("FAIL", None, report)
                self.assertIn("queued #1", self.lane.act_on_pr(REPO, 20, self.ledger))
                self.assertEqual(self.board_items(self.owner_board), [])
        multi_access = f"Critical: gh pr diff 20 -R {REPO} failed with HTTP 403\nMinor: gh api repos/{REPO}/pulls/20 returned 404\nVERDICT: FAIL"
        self.assertIn("blocked by GitHub repo-access failure", block(REPO, 20, "a" * 40, multi_access, {}, Mock(return_value="wrote"), Mock(), {REPO: {"key": "AT"}}, False, Mock()))


if __name__ == "__main__":
    unittest.main()
