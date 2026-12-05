"""Proof tests for auto-releasing claims on holder thread completion or PR merge."""
from contextlib import ExitStack
from datetime import datetime
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

BIN = Path(__file__).resolve().parents[1] / "coordinator" / "bin"
if str(BIN) not in sys.path:
    sys.path.insert(0, str(BIN))

import claims
import journal
from tests.test_gatekeep_backstop_reviewer import load_coordq
from tests.test_supervisor_events_proof import load_supervisor, row

REPO = "shyamsivakumar/mac-ops"
HEAD = "a" * 40


def at(clock):
    return datetime.fromisoformat(f"2026-12-05T{clock}+03:00").timestamp()


class ClaimsAutoReleaseBoardProof(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.root = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        self.journal_dir = self.root / "journal"
        self.clock = 1767225600.0
        self.stack.enter_context(patch.dict(os.environ, {
            "COORD_JOURNAL_DIR": str(self.journal_dir),
            "COORD_INBOX_HOOK": "off",
        }))
        self.stack.enter_context(patch.object(journal, "installation_receipt", return_value={}))
        self.stack.enter_context(patch.object(journal.time, "time", side_effect=lambda: self.clock))
        self.stack.enter_context(patch.object(claims.time, "time", side_effect=lambda: self.clock))

    def test_pr_merge_events_release_ticket_and_pr_claims_and_unblock_preview(self):
        for event in ("merged", "merged_outside_lane"):
            with self.subTest(event=event):
                for held in claims.live():
                    claims.release(held["data"]["claim_id"])
                ticket_claim = claims.claim(f"{REPO}#10", ["src/a.py"], f"ticket:{REPO}#10:a1", 3600, None)["data"]
                pr_claim = claims.claim(
                    f"{REPO}#25", ["src/b.py"], f"fix:{REPO}#25:{HEAD} (coordq #1)", 3600, None,
                    pr=25, thread="th-fix-25",
                )["data"]
                other_claim = claims.claim(f"{REPO}#30", ["src/c.py"], f"fix:{REPO}#30:{HEAD}", 3600, None, pr=30)["data"]

                journal.emit(event, "merge_watch", repo=REPO, pr=25, ticket=10, head=HEAD)

                # Preview ignores stale merged claims before any write occurs.
                claims.claim(f"{REPO}#99", ["src/a.py", "src/b.py"], "next-owner", 60, None, preview=True)
                with self.assertRaisesRegex(claims.Refused, "src/c.py held"):
                    claims.claim(f"{REPO}#99", ["src/c.py"], "next-owner", 60, None, preview=True)

                live = claims.live()
                self.assertEqual([r["data"]["claim_id"] for r in live], [other_claim["claim_id"]])
                for ref, cid in ((f"{REPO}#10", ticket_claim["claim_id"]), (f"{REPO}#25", pr_claim["claim_id"])):
                    releases = [r["data"] for r in claims.audit(ref)
                                if r["data"]["claim_id"] == cid and r["data"]["action"] == "release"]
                    self.assertEqual([r["reason"] for r in releases], ["pr_merged"])

    def test_partial_merge_releases_only_merged_pr_and_keeps_ticket_claim(self):
        ticket_claim = claims.claim(f"{REPO}#10", ["src/a.py"], f"ticket:{REPO}#10:a1", 3600, None)["data"]
        claims.claim(
            f"{REPO}#25", ["src/b.py"], f"fix:{REPO}#25:{HEAD} (coordq #1)", 3600, None,
            pr=25, thread="th-fix-25",
        )
        journal.emit("partial_merged", "ticket", repo=REPO, pr=25, ticket=10, head=HEAD)
        claims.claim(f"{REPO}#99", ["src/b.py"], "next-owner", 60, None, preview=True)
        with self.assertRaisesRegex(claims.Refused, "src/a.py held"):
            claims.claim(f"{REPO}#99", ["src/a.py"], "next-owner", 60, None, preview=True)
        self.assertEqual([r["data"]["claim_id"] for r in claims.live()], [ticket_claim["claim_id"]])
        self.assertEqual(claims.audit(f"{REPO}#25")[-1]["data"]["reason"], "pr_merged")

    def test_reacquired_claim_after_merge_stays_held_even_at_same_timestamp(self):
        first = claims.claim(f"{REPO}#10", ["src/a.py"], f"ticket:{REPO}#10:a1", 3600, None)["data"]
        journal.emit("merged", "merge_watch", repo=REPO, pr=25, ticket=10, head=HEAD)
        second = claims.claim(f"{REPO}#10", ["src/a.py"], f"ticket:{REPO}#10:a2", 3600, None)["data"]
        self.assertNotEqual(second["claim_id"], first["claim_id"])
        self.assertEqual([r["data"]["claim_id"] for r in claims.live()], [second["claim_id"]])

    def test_holder_thread_completion_releases_non_ticket_claim_and_preserves_active_and_reused_threads(self):
        claims.claim(
            f"{REPO}#41", ["src/a.py"], f"fix:{REPO}#41:{HEAD} (coordq #2)", 3600, None,
            pr=41, thread="th-run-1",
        )
        active_claim = claims.claim(
            f"{REPO}#42", ["src/b.py"], f"fix:{REPO}#42:{HEAD} (coordq #3)", 3600, None,
            pr=42, thread="th-run-2",
        )["data"]
        ticket_claim = claims.claim(
            f"{REPO}#12", ["src/c.py"], f"ticket:{REPO}#12:a1", 3600, None, thread="th-run-1",
        )["data"]

        # Non-terminal event does not release anything.
        journal.emit("thread_ended", "coordq", thread="th-run-2", status="running")
        self.assertEqual(len(claims.live()), 3)

        # Terminal completion of th-run-1 releases pr_claim, keeps active_claim and ticket_claim.
        journal.emit("attempt_ended", "coordq", attempt=f"fix:{REPO}#41:{HEAD}", thread="th-run-1", outcome="completed")
        claims.claim(f"{REPO}#99", ["src/a.py"], "next", 60, None, preview=True)
        self.assertEqual(
            {r["data"]["claim_id"] for r in claims.live()},
            {active_claim["claim_id"], ticket_claim["claim_id"]},
        )
        self.assertEqual(claims.audit(f"{REPO}#41")[-1]["data"]["reason"], "thread_completed")

        # Reusing th-run-1 via handover on active_claim stays held until a later terminal event.
        claims._change("handover", active_claim["claim_id"], thread="th-run-1")
        self.assertEqual(
            {r["data"]["claim_id"] for r in claims.live()},
            {active_claim["claim_id"], ticket_claim["claim_id"]},
        )
        journal.emit("thread_ended", "coordq", thread="th-run-1", status="completed")
        self.assertEqual([r["data"]["claim_id"] for r in claims.live()], [ticket_claim["claim_id"]])

        # Direct release_for_thread releases explicitly held thread claim.
        direct = claims.claim(f"{REPO}#43", ["src/d.py"], "worker-43", 3600, None, thread="th-direct")["data"]
        released = claims.release_for_thread("th-direct")
        self.assertEqual([r["data"]["claim_id"] for r in released], [direct["claim_id"]])
        self.assertEqual(released[0]["data"]["reason"], "thread_completed")
        self.assertNotIn(direct["claim_id"], {r["data"]["claim_id"] for r in claims.live()})


class CoordqClaimAutoReleaseProof(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.root = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        self.stack.enter_context(patch.dict(os.environ, {
            "COORDQ_DIR": str(self.root),
            "COORD_JOURNAL_DIR": str(self.root / "journal"),
            "COORD_INBOX_HOOK": "off",
            "ORB_DISPATCH": "0",
        }))
        self.q = load_coordq()
        self.q.save({"next": 1, "items": []})
        self.stack.enter_context(patch.object(self.q, "kill_switch_on", return_value=False))
        self.stack.enter_context(patch.object(self.q, "cap", return_value=20))
        self.stack.enter_context(patch.object(self.q, "review_max", return_value=20))
        self.stack.enter_context(patch.object(self.q, "rebalance_launch_args", side_effect=lambda args, *_a, **_kw: args))
        self.stack.enter_context(patch.object(self.q, "wants_rules", return_value=False))
        self.stack.enter_context(patch.object(self.q, "reviewer_cooling", return_value=False))
        self.stack.enter_context(patch.object(self.q.journal, "installation_receipt", return_value={}))
        self.active = set()
        self.stack.enter_context(patch.object(self.q, "live", side_effect=lambda: len(self.active)))
        self.stack.enter_context(patch.object(self.q, "active_thread_ids", side_effect=lambda: self.active.copy()))
        self.stack.enter_context(patch.object(self.q, "live_runner", return_value=None))

    def test_send_without_run_id_holds_while_running_and_releases_on_completion(self):
        owner = f"fix:{REPO}#55:{HEAD} (coordq #1)"
        thread = "th-send-55"
        queue = self.q.load()
        queue["items"].append({
            "id": 1,
            "tool": "t3_thread_send",
            "args": {"threadId": thread, "message": "fix it", "clientRequestId": f"fix:{REPO}#55:{HEAD}"},
            "pre": [],
            "title": "Fix #55",
            "priority": 0,
            "claim": [REPO, 55, ["src/a.py"], owner, HEAD, "main", "b" * 40],
        })
        queue["next"] = 2
        self.q.save(queue)

        self.active.add(thread)
        pr_reply = [{"state": "open", "head": {"sha": HEAD}, "base": {"ref": "main", "sha": "b" * 40}}]
        with patch.object(self.q, "call", return_value=(0, "{}")), \
             patch.object(self.q, "gh_json", return_value=pr_reply):
            self.q.drain()
        held, = claims.live()
        self.assertEqual(held["data"]["thread"], thread)
        self.assertEqual(held["data"]["pr"], 55)

        # Still active -> must stay held.
        with patch.object(self.q, "thread_status_or_none", return_value="running"):
            self.q.drain()
        self.assertEqual([r["data"]["claim_id"] for r in claims.live()], [held["data"]["claim_id"]])

        # Thread completes and leaves active set -> claim is released.
        self.active.clear()
        with patch.object(self.q, "thread_status_or_none", return_value="completed"):
            self.q.drain()
        self.assertEqual(claims.live(), [])
        self.assertEqual(claims.audit(f"{REPO}#55")[-1]["data"]["reason"], "thread_completed")

    def test_reconcile_reservations_releases_claim_when_holder_thread_completes(self):
        active_thread, done_thread = "th-res-56", "th-res-57"
        active = claims.claim(f"{REPO}#56", ["src/b.py"], f"check:{REPO}#56:{HEAD} (coordq #9)", 3600, None,
                              pr=56, thread=active_thread)["data"]
        claims.claim(f"{REPO}#57", ["src/c.py"], f"check:{REPO}#57:{HEAD} (coordq #10)", 3600, None,
                     pr=57, thread=done_thread)
        now = self.q.time.time()
        queue = {
            "items": [],
            "reserved": {"9": now, "10": now},
            "reservedThreads": {
                "9": self.q.LAUNCH_RECORD + active_thread,
                "10": self.q.LAUNCH_RECORD + done_thread,
            },
        }
        self.q.reconcile_reservations(
            queue, {active_thread}, statuses={active_thread: "running", done_thread: "completed"},
        )
        self.assertEqual([r["data"]["claim_id"] for r in claims.live()], [active["claim_id"]])
        self.assertEqual(claims.audit(f"{REPO}#57")[-1]["data"]["reason"], "thread_completed")


class SupervisorClaimAutoReleaseProof(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.root = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        self.sup = load_supervisor()
        self.clock = at("10:00:00")
        self.stack.enter_context(patch.dict(os.environ, {
            "COORD_JOURNAL_DIR": str(self.root),
            "COORD_INBOX_HOOK": "off",
        }))
        self.stack.enter_context(patch.object(journal.time, "time", side_effect=lambda: self.clock))
        self.stack.enter_context(patch.object(claims.time, "time", side_effect=lambda: self.clock))
        self.stack.enter_context(patch.object(journal, "installation_receipt", return_value={}))
        self.journal = Path(journal.journal_path(self.clock))
        self.queue_path = self.root / "queue.json"
        self.queue_path.write_text('{"items": []}')
        self.q = load_coordq()
        self.q.DIR = str(self.root)
        self.q.TICKETS_CONFIG = str(self.root / "tickets.json")
        Path(self.q.TICKETS_CONFIG).write_text(json.dumps({"repos": {REPO: {"key": "MO"}}}))
        self.status = {}
        self.receipts = {}
        self.prs = []
        self.pr_details = {}
        self.logs = []
        self.q.read_receipts = lambda: dict(self.receipts)
        self.q.thread_status_or_none = lambda thread: self.status.get(thread)
        self.q.gh_json = self._github
        self.q.log = self.logs.append

    def _github(self, url, **kwargs):
        if "/pulls?" in url:
            return list(self.prs)
        if "/pulls/" in url:
            num = int(url.rsplit("/", 1)[-1])
            return [self.pr_details.get(num, {"number": num, "state": "closed", "merged_at": None})]
        return [{"state": "open", "labels": [{"name": "stage:started"}]}]

    def _append(self, clock, event, **fields):
        with self.journal.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(row(at(clock), event, **fields)) + "\n")

    def _run_pass(self, clock):
        self.clock = at(clock)
        pulls = {}
        return self.sup.pass_once(
            self.queue_path,
            lambda *args: self.sup._recover(self.q, pulls, *args),
            log=self.q.log,
            now=self.clock,
            handle_claims=lambda *args: self.sup._claim_pass(self.q, pulls, *args),
        )

    def test_supervisor_releases_on_pr_merge_and_thread_completion_but_keeps_active_open_claims(self):
        # 1. Open PR with running thread -> stays held.
        live_pr = claims.claim(
            f"{REPO}#101", ["src/open.py"], f"fix:{REPO}#101:{HEAD} (coordq #1)", 3600, None,
            pr=101, thread="th-101",
        )["data"]
        # 2. Open PR whose holder thread completed -> released.
        done_pr = claims.claim(
            f"{REPO}#102", ["src/done.py"], f"fix:{REPO}#102:{HEAD} (coordq #2)", 3600, None,
            pr=102, thread="th-102",
        )["data"]
        # 3. PR affirmatively merged (merged_at set) even while thread still appears running -> released.
        merged_pr = claims.claim(
            f"{REPO}#103", ["src/merged.py"], f"fix:{REPO}#103:{HEAD} (coordq #3)", 3600, None,
            pr=103, thread="th-103",
        )["data"]
        # 4. Open PR with active launchAttempt in queue -> stays held.
        inflight_pr = claims.claim(
            f"{REPO}#104", ["src/inflight.py"], f"fix:{REPO}#104:{HEAD} (coordq #4)", 3600, None,
            pr=104, thread="th-104",
        )["data"]
        # 5. Closed unmerged PR with running holder -> stays held (F1).
        closed_unmerged_pr = claims.claim(
            f"{REPO}#105", ["src/unmerged.py"], f"fix:{REPO}#105:{HEAD} (coordq #5)", 3600, None,
            pr=105, thread="th-105",
        )["data"]
        # 6. Ticket claim with open unmerged PR -> stays held.
        open_ticket = claims.claim(f"{REPO}#201", ["src/t201.py"], f"ticket:{REPO}#201:a1", 3600, None)["data"]
        # 7. Ticket claim whose PR merged (recorded in journal) -> released cleanly without deferred error.
        merged_ticket = claims.claim(f"{REPO}#202", ["src/t202.py"], f"ticket:{REPO}#202:a1", 3600, None)["data"]

        self.queue_path.write_text(json.dumps({
            "items": [],
            "launchAttempts": {f"fix:{REPO}#104:{HEAD}": {"claim": inflight_pr["claim_id"], "thread": "th-104"}},
        }))
        self.receipts = {
            f"ticket:{REPO}#201:a1": "th-201",
            f"ticket:{REPO}#202:a1": "th-202",
        }
        self.status = {
            "th-101": "running",
            "th-102": "completed",
            "th-103": "running",
            "th-104": "completed",
            "th-105": "running",
            "th-201": "completed",
            "th-202": "running",
        }
        self.prs = [
            {"number": 101, "title": "Fix open PR", "body": None},
            {"number": 102, "title": "Fix done thread PR", "body": None},
            {"number": 104, "title": "Fix inflight PR", "body": None},
            {"number": 301, "title": "Refs #201", "body": None},
        ]
        self.pr_details = {
            103: {"number": 103, "state": "closed", "merged_at": "2026-12-05T06:01:00Z"},
            105: {"number": 105, "state": "closed", "merged_at": None},
        }
        self._append("10:01:00", "merged", repo=REPO, pr=302, ticket=202, head=HEAD)

        actions = self._run_pass("10:02:00")
        self.assertCountEqual(
            actions,
            [
                {"action": "release", "key": done_pr["owner"]},
                {"action": "release", "key": merged_pr["owner"]},
                {"action": "release", "key": merged_ticket["owner"]},
            ],
        )
        self.assertEqual(self.logs, [])
        self.assertEqual(
            {r["data"]["claim_id"] for r in claims.live()},
            {
                live_pr["claim_id"],
                inflight_pr["claim_id"],
                closed_unmerged_pr["claim_id"],
                open_ticket["claim_id"],
            },
        )

    def test_standalone_claim_actions_releases_on_thread_ended_and_keeps_open_running(self):
        open_c = {
            "repo": REPO, "ticket": 50, "ts": 100.0,
            "data": {"claim_id": "c-open", "owner": f"fix:{REPO}#50:{HEAD}", "pr": 50, "thread": "th-50"},
        }
        done_c = {
            "repo": REPO, "ticket": 51, "ts": 100.0,
            "data": {"claim_id": "c-done", "owner": f"fix:{REPO}#51:{HEAD}", "pr": 51, "thread": "th-51"},
        }
        rows = [row(110.0, "thread_ended", thread="th-51", data={"status": "completed"})]
        prs = {REPO: [{"number": 50, "title": "Open 50"}, {"number": 51, "title": "Open 51"}]}
        actions = self.sup.claim_actions(rows, [open_c, done_c], prs, now=120.0)
        self.assertEqual([(a["action"], a["key"]) for a in actions], [("release", done_c["data"]["owner"])])

    def test_release_identity_closed_unmerged_and_completed_sibling(self):
        def mk(holder, repo="ops", num=7):
            return {
                "repo": repo, "ticket": num, "ts": 1,
                "data": {"claim_id": holder, "owner": f"fix:{repo}#{num}:{holder}", "pr": num, "thread": holder, "expires_at": 9999999999.0},
            }
        # F1: closed unmerged PR with running holder keeps its claim.
        self.assertEqual(self.sup.claim_actions([], [mk("running")], {"ops": []}, inactive={}, limits={}), [])
        # F2: completed sibling thread releases only its own claim, never the running sibling.
        actions = self.sup.claim_actions(
            [], [mk("done"), mk("running")], {"ops": [{"number": 7}]}, inactive={("ops", 7): "done"}, limits={},
        )
        self.assertEqual([a["claim"]["data"]["thread"] for a in actions], ["done"])
        # Dropped ticket claim (inactive[key] = None) must not release a running non-ticket claim on same key.
        self.assertEqual(
            self.sup.claim_actions([], [mk("running")], {"ops": [{"number": 7}]}, inactive={("ops", 7): None}, limits={}),
            [],
        )
        # F2 end-to-end through _claim_pass: two sibling claims sharing (repo, ticket) release only the completed holder.
        self.prs = [{"number": 106, "title": "Sibling PR", "body": None}]
        self.status = {"th-sib-done": "completed", "th-sib-run": "running"}
        sib_done = mk("th-sib-done", repo=REPO.lower(), num=106)
        sib_run = mk("th-sib-run", repo=REPO.lower(), num=106)
        released_ids = []
        with patch.object(self.sup.claim_board, "release", side_effect=lambda cid, **_kw: released_ids.append(cid)):
            pass_actions = self.sup._claim_pass(self.q, {}, [], {"items": []}, at("10:02:00"), [sib_done, sib_run])
        self.assertEqual(released_ids, ["th-sib-done"])
        self.assertEqual([a["key"] for a in pass_actions], [sib_done["data"]["owner"]])

    def test_supervisor_edge_cases_partial_merge_same_ts_and_truncated_pr_list(self):
        # 1. release_for_thread never releases ticket: claims by thread match.
        t_claim = claims.claim(f"{REPO}#300", ["src/t300.py"], f"ticket:{REPO}#300:a1", 3600, None, thread="th-t300")["data"]
        self.assertEqual(claims.release_for_thread("th-t300"), [])
        self.assertEqual([r["data"]["claim_id"] for r in claims.live()], [t_claim["claim_id"]])

        # 2. partial_merged does not release running ticket claim or ticket claim with sibling PR.
        running_ticket = {"repo": REPO, "ticket": 301, "ts": 100.0, "data": {"claim_id": "c-t301", "owner": f"ticket:{REPO}#301:a1"}}
        sibling_ticket = {"repo": REPO, "ticket": 302, "ts": 100.0, "data": {"claim_id": "c-t302", "owner": f"ticket:{REPO}#302:a1"}}
        same_ts_pr = {"repo": REPO, "ticket": 52, "ts": 100.0, "data": {"claim_id": "c-52", "owner": f"fix:{REPO}#52:{HEAD}", "pr": 52, "thread": "th-52"}}
        truncated_pr = {"repo": REPO, "ticket": 500, "ts": 100.0, "data": {"claim_id": "c-500", "owner": f"fix:{REPO}#500:{HEAD}", "pr": 500, "thread": "th-500"}}
        rows = [
            row(90.0, "ticket_started", repo=REPO, ticket=301, attempt=1, kind="build"),
            row(100.0, "thread_ended", thread="th-52", data={"status": "completed"}),
            row(100.0, "merged", repo=REPO, pr=52, ticket=52, head=HEAD),
            row(110.0, "partial_merged", repo=REPO, pr=401, ticket=301, head=HEAD),
            row(110.0, "partial_merged", repo=REPO, pr=402, ticket=302, head=HEAD),
        ]
        prs = {REPO: [{"number": 52, "title": "Open 52"}, {"number": 403, "title": "Refs #302"}]}
        self.assertEqual(self.sup.claim_actions(rows, [running_ticket, sibling_ticket, same_ts_pr], prs, now=120.0), [])
        # Truncated 100-PR page must not falsely treat PR #500 as merged.
        hundred = {REPO: [{"number": n, "title": f"Open {n}"} for n in range(1, 101)]}
        self.assertEqual(self.sup.claim_actions([], [truncated_pr], hundred, now=120.0), [])


if __name__ == "__main__":
    unittest.main()
