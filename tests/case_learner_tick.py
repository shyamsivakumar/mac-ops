import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from coordinator.bin import learner, status_line


class FastLearnerTest(unittest.TestCase):
    def test_wait_reason(self):
        cases = {
            "overlaps #1620 on runner.py": ("file_claim", "file", "runner.py"),
            "claims: runner.py::run,stop held by worker (owner/repo#4)": ("function_claim", "functions", ["run", "stop"]),
            "overlaps #1620 on coupled cell Gate x Drive": ("coupled_cell", "cell", "Gate x Drive"),
            "text blockers: owner/repo#9 is open": ("dependency", "blockers", ["owner/repo#9"]),
            "open pull request #20 already references this issue": ("review_queue", "blockers", ["#20"]),
            "maxBuilders=6 reached (6 live or queued builders)": ("load", "blockers", []),
            "unexpected format": ("unknown", "blockers", []),
        }
        for text, (kind, field, value) in cases.items():
            with self.subTest(text=text):
                result = learner.wait_reason(text)
                self.assertEqual((result["reason"], result[field]), (kind, value))

    def test_replay_clears_a_started_ticket_and_preserves_all_overlaps(self):
        row = {"ts": 1700, "repo": "owner/repo", "ticket": 1, "row_id": "journal:1"}
        rows = [{**row, "event": "start_deferred", "data": {"overlaps": [
            {"ref": 3, "path": "runner.py"}, {"ref": 2, "path": "claims.py::live"}]}},
            {**row, "event": "builder_capacity", "data": {"max": 6, "live": 4}},
            {**row, "event": "ticket_started", "ts": 1900, "data": {}}]
        first, second = learner.replay(rows, 1800, 3600)
        wait, capacity = first[1]
        self.assertEqual([r["blockers"] for r in wait["predicted"]["reasons"]], [["#3"], ["#2"]])
        self.assertEqual(wait["evidence"], ["journal:1"])
        self.assertEqual(capacity["predicted"]["idle"], 2)
        self.assertEqual(second, (3600, []))

    def test_wait_survives_a_suppressed_retry_and_uses_canonical_evidence(self):
        with TemporaryDirectory() as directory:
            Path(directory, "events-1970-01.jsonl").write_text(
                '{"ts":1700,"event":"refused","repo":"owner/repo","ticket":1,"data":{"reason":"text blockers: #9"}}\n'
            )
            rows, _ = status_line.read_journal(directory, 0, 5400)
        ticks = learner.replay(rows, 1800, 5400)
        self.assertEqual(ticks[1][1][0]["evidence"], ["events-1970-01.jsonl:1"])
        self.assertEqual(ticks[2], (5400, []))

    def recommendation(self, waits):
        rows = [{"event": "builder_capacity", "ts": ts, "data": {"max": 6, "live": 3}}
                for ts in (1799, 3599)]
        rows.extend({**row, "ts": ts} for row in waits for ts in (1798, 3598))
        return learner.levers(learner.replay(rows, 1800, 3600))

    def test_identical_short_claim_refs_in_different_repos_are_distinct(self):
        result = self.recommendation([
            {"event": "refused", "repo": repo, "ticket": 1, "data": {"reason": "overlaps #9 on runner.py"}}
            for repo in ("owner/one", "owner/two")])
        self.assertEqual(result["frees"], ["owner/one#1"])
        self.assertEqual(result["predicted"]["change"], -1)

    def test_shared_qualified_dependency_can_free_tickets_in_two_repos(self):
        result = self.recommendation([
            {"event": "refused", "repo": repo, "ticket": 1,
             "data": {"reason": "blocked by open owner/one#9"}}
            for repo in ("owner/one", "owner/two")])
        self.assertEqual(result["frees"], ["owner/one#1", "owner/two#1"])
        self.assertEqual(result["predicted"]["change"], -2)

    def test_only_tickets_with_no_other_waits_count_toward_a_claim_lever(self):
        row = {"repo": "owner/repo", "event": "start_deferred"}
        claim = {"ref": 9, "path": "runner.py"}
        result = self.recommendation([
            {**row, "ticket": 1, "data": {"overlaps": [claim, {"ref": 7, "path": "claims.py"}]}},
            {**row, "ticket": 2, "data": {"overlaps": [claim]}},
            {**row, "ticket": 3, "data": {"overlaps": [claim, None]}},
            {**row, "ticket": 4, "event": "refused",
             "data": {"reason": "runner.py held by worker (owner/repo#9)"}},
            {**row, "ticket": 5, "event": "refused", "data": {"reason": "blocked by open #8, #9"}},
        ])
        self.assertEqual(result["frees"], ["owner/repo#2", "owner/repo#4"])
        self.assertEqual(result["predicted"]["change"], -2)
        self.assertIsNone(self.recommendation([{**row, "ticket": 3, "data": {"overlaps": [claim, None]}}]))
        self.assertIsNone(self.recommendation([{**row, "ticket": 5, "event": "refused",
                                               "data": {"reason": "blocked by open #8, #9"}}]))

    def test_dependency_without_a_ticket_has_no_fast_track_target(self):
        result = self.recommendation([
            {"event": "refused", "repo": "owner/repo", "ticket": 1,
             "data": {"reason": "text blockers: waiting for a decision"}},
        ])
        self.assertIsNone(result)

    def test_function_waits_name_and_distinguish_the_functions(self):
        result = self.recommendation([
            {"event": "refused", "repo": "owner/repo", "ticket": number,
             "data": {"reason": f"overlaps #9 on runner.py::{name}"}}
            for number, name in ((1, "start"), (2, "stop"))])
        self.assertEqual(result["frees"], ["owner/repo#1"])
        self.assertEqual(result["lever"], "Review function claims on runner.py::start #9")

    def test_short_dependency_ref_honors_hold_without_matching_a_pr_number(self):
        row = {"repo": "owner/repo", "event": "refused"}
        result = self.recommendation([
            {**row, "ticket": 9, "data": {"reason": "on hold (stage:hold); only Shyam clears it"}},
            {**row, "ticket": 1, "data": {"reason": "blocked by open #9"}},
        ])
        self.assertEqual(result["predicted"]["kind"], "hold")
        self.assertEqual(result["frees"], ["owner/repo#9"])
        self.assertEqual(result["predicted"]["change"], -1)
        result = self.recommendation([
            {**row, "ticket": 9, "data": {"reason": "on hold (stage:hold); only Shyam clears it"}},
            {**row, "ticket": 1, "data": {"reason": "open pull request #9 already references this issue"}},
            {**row, "ticket": 2, "data": {"reason": "open pull request #9 already references this issue"}},
        ])
        self.assertEqual(result["predicted"]["kind"], "review_queue")
        self.assertEqual(result["frees"], ["owner/repo#1", "owner/repo#2"])

    def test_compound_refusals_only_credit_tickets_with_one_open_dependency(self):
        row = {"repo": "owner/repo", "event": "refused"}
        result = self.recommendation([
            {**row, "ticket": 1, "data": {
                "reason": 'blocked by open owner/repo#9; text blockers: the body requires an approval before building: "Wait; #9 is still open"'}},
            {**row, "ticket": 2, "data": {
                "reason": "blocked by open owner/repo#9; text blockers: KEY-4 (#9) is still open"}},
            {**row, "ticket": 3, "data": {
                "reason": 'text blockers: the body requires an approval before building: "Review #9"'}},
            {**row, "ticket": 4, "data": {
                "reason": "text blockers: owner/repo#9 is still open; owner/repo#8 is still open"}},
        ])
        self.assertEqual(result["frees"], ["owner/repo#2"])
        self.assertEqual(result["predicted"]["change"], -1)

    def test_unverified_text_dependencies_never_receive_a_fast_track(self):
        for reason in (
            "blocked by open owner/repo#9; text blockers: unrecognized condition",
            "blocked by open owner/repo#9,",
            "text blockers: owner/repo#9 could not be read",
            "text blockers: owner/repo#9 is not merged",
            "issue is closed; text blockers: owner/repo#9 is still open",
        ):
            with self.subTest(reason=reason):
                self.assertIsNone(self.recommendation([
                    {"event": "refused", "repo": "owner/repo", "ticket": 1, "data": {"reason": reason}},
                ]))

    def test_new_refusal_replaces_approval_after_it_clears(self):
        row = {"event": "refused", "repo": "owner/repo", "ticket": 1}
        rows = [
            {**row, "ts": 1700, "data": {
                "reason": 'blocked by open owner/repo#9; text blockers: the body requires an approval before building: "Wait"'}},
            {**row, "ts": 3500, "data": {"reason": "blocked by open owner/repo#9"}},
        ]
        rows.extend({"event": "builder_capacity", "ts": ts, "data": {"max": 6, "live": 3}}
                    for ts in (1799, 3599))
        ticks = learner.replay(rows, 1800, 3600)
        waits = next(f for f in ticks[0][1] if f["query"] == "wait")
        self.assertEqual(waits["predicted"]["reasons"], [
            {"reason": "dependency", "blockers": ["owner/repo#9"]}, {"reason": "approval", "blockers": []},
        ])
        self.assertEqual(learner.levers(ticks)["frees"], ["owner/repo#1"])

    def test_closed_ticket_leaves_the_queue_until_a_fresh_wait(self):
        row = {"repo": "owner/repo", "ticket": 1}
        ready = {**row, "event": "enqueued", "kind": "build", "ts": 1600, "data": {}}
        wait = {**row, "event": "refused", "ts": 3500, "data": {"reason": "blocked by open #9"}}
        capacity = [{"event": "builder_capacity", "ts": ts, "data": {"max": 6, "live": 3}}
                    for ts in (1799, 3599, 5399)]
        for event, data in (
            ("refused", {"reason": "issue is closed; text blockers: #9 is open"}),
            ("ticket_closed", {}),
        ):
            with self.subTest(event=event):
                close = {**row, "event": event, "ts": 1700, "data": data, "row_id": "journal:7"}
                ticks = learner.replay([ready, close, wait, *capacity], 1800, 5400)
                self.assertEqual(learner.idle_while_blocked(ticks[0][1]), 0)
                self.assertIsNone(learner.levers(ticks[:2]))
                self.assertEqual(learner.levers(ticks)["frees"], ["owner/repo#1"])
                self.assertEqual(learner.liveness(ticks)["late"], [])
                departure = next(f for f in ticks[0][1] if f["query"] == "queue_exit")
                self.assertEqual(departure["evidence"], ["journal:7"])

    def test_fast_track_uses_the_dependency_tickets_journal_state(self):
        def refusal(ticket, ts, reason, repo="owner/one"):
            return {"repo": repo, "ticket": ticket, "ts": ts, "event": "refused", "data": {"reason": reason}}

        rows = [
            {"event": "builder_capacity", "ts": at - 1, "data": {"max": 6, "live": 3}}
            for at in (1800, 3600, 5400)
        ]
        for at in (1780, 3580, 5380):
            rows.extend([
                refusal(1, at, "blocked by open #9"),
                refusal(2, at, "text blockers: OWNER/ONE#9 is still open", repo="owner/two"),
                refusal(3, at, "open pull request #9 already references this issue"),
            ])
        target = {"repo": "Owner/One", "ticket": "9", "ts": 3900, "data": {}}
        closed = {**target, "event": "ticket_closed"}
        restarted = {**target, "event": "ticket_started"}
        cases = [
            ("closed", [closed], "review_queue"),
            ("abandoned", [{**target, "event": "ticket_abandoned"}], "review_queue"),
            ("closed refusal", [refusal(9, 3900, "issue is closed; text blockers: #50 is open")], "review_queue"),
            ("restarted", [closed, restarted], "dependency"),
            ("closed after start", [restarted, closed], "review_queue"),
            ("different repo", [{**closed, "repo": "owner/other"}], "dependency"),
            ("future close", [{**closed, "ts": 5500}], "dependency"),
            ("partial merge", [{**target, "event": "partial_merged"}], "dependency"),
        ]
        for case, transitions, expected in cases:
            with self.subTest(case=case):
                inputs = [*rows, *transitions]
                ticks = learner.replay(inputs, 1800, 5400)
                self.assertEqual(learner.levers(ticks[:2])["predicted"]["kind"], "dependency")
                prior = {"event": "learner_tick", "ts": 3600,
                         "data": {"boundary": 3600, "findings": ticks[1][1]}}
                live = learner.tick([*inputs, prior], now=5400)
                for findings in (ticks[-1][1], live):
                    top = next(f for f in findings if f["query"] == "top_lever" and f["checked"] is None)
                    self.assertEqual(top["predicted"]["kind"], expected)
                    freed = ["owner/one#1", "owner/two#2"] if expected == "dependency" else ["owner/one#3"]
                    self.assertEqual(top["frees"], freed)
                    self.assertEqual(top["predicted"]["change"], -len(freed))
                    wait = next(f for f in findings if f["query"] == "wait" and f["frees"] == ["owner/one#1"])
                    self.assertEqual(wait["predicted"]["reasons"], [{"reason": "dependency", "blockers": ["#9"]}])

    def test_closed_dependency_survives_the_journal_window_in_live_and_replay(self):
        row = {"repo": "owner/repo", "ticket": 1, "event": "refused", "data": {"reason": "blocked by open #9"}}
        capacity = {"event": "builder_capacity", "data": {"max": 6, "live": 3}}
        closed = {**row, "ticket": 9, "event": "ticket_closed", "ts": 1700, "data": {}}
        prior_at = 86400
        prior = learner.tick([closed, {**row, "ts": prior_at - 2}, {**capacity, "ts": prior_at - 1}], now=prior_at)
        receipt = {"event": "learner_tick", "ts": prior_at,
                   "data": {"boundary": prior_at, "findings": prior}}
        next_at = prior_at + learner.TICK
        rows = [receipt, {**row, "ts": next_at - 2}, {**capacity, "ts": next_at - 1},
                {**row, "ts": next_at + learner.TICK - 2}, {**capacity, "ts": next_at + learner.TICK - 1}]
        for restarted in (False, True):
            with self.subTest(restarted=restarted):
                inputs = rows + [{**closed, "event": "ticket_started", "ts": 2500}] if restarted else rows
                for findings in (learner.tick(inputs, now=next_at),
                                 learner.replay(inputs, next_at, next_at + learner.TICK)[-1][1]):
                    candidates = [f["frees"] for f in findings if f["query"] == "top_lever" and f["checked"] is None]
                    self.assertEqual(candidates, [["owner/repo#1"]] if restarted else [])

    def test_liveness_matches_ticket_lifecycle_across_repository_casing(self):
        ready = {"repo": "Owner/One", "ticket": 9, "ts": 1700,
                 "event": "enqueued", "kind": "build", "data": {}}
        closed = {**ready, "repo": "owner/one", "ts": 1900, "event": "ticket_closed"}
        ticks = learner.replay([ready, closed], 1800, 5400)
        self.assertEqual(learner.liveness(ticks)["violations"], 0)

    def test_live_tick_accepts_old_receipts_containing_closed_waits(self):
        capacity = {"event": "builder_capacity", "data": {"max": 6, "live": 3}}
        legacy = learner.tick([{**capacity, "ts": 1790}], now=1800)
        legacy.append({
            "version": learner.VERSION, "query": "wait", "evidence": ["journal:7"], "lever": None,
            "frees": ["owner/repo#1"], "checked": None,
            "predicted": {"metric": "waiting_tickets", "change": -1,
                          "reasons": [learner.wait_reason("issue is closed")]},
        })
        receipt = {"event": "learner_tick", "data": {"boundary": 1800, "findings": legacy}}
        wait = {"repo": "owner/repo", "ticket": 2, "event": "refused", "ts": 3500,
                "data": {"reason": "blocked by open #9"}}
        findings = learner.tick([receipt, wait, {**capacity, "ts": 3590}], now=3600)
        self.assertFalse(any(f["query"] == "top_lever" for f in findings))

    def test_live_tick_checks_the_original_reason_for_older_receipts(self):
        capacity = {"event": "builder_capacity", "data": {"max": 6, "live": 3}}
        close = {"repo": "owner/repo", "ticket": 1, "event": "refused", "ts": 1700,
                 "data": {"reason": "issue is closed; text blockers: #9 is open"}, "row_id": "journal:7"}
        wait = {**close, "ticket": 2, "ts": 3500, "data": {"reason": "blocked by open #9"}, "row_id": "journal:8"}
        for reason, tickets in (("dependency", ["owner/repo#1"]), ("unknown", ["owner/repo#1"]), ("closed_issue", [])):
            with self.subTest(reason=reason):
                legacy = learner.tick([{**capacity, "ts": 1790}], now=1800)
                legacy.append({
                    "version": learner.VERSION, "query": "wait", "evidence": ["journal:7"], "lever": None,
                    "frees": tickets, "checked": None, "predicted": {"reasons": [{"reason": reason, "blockers": []}]},
                })
                receipt = {"event": "learner_tick", "ts": 1810, "data": {"boundary": 1800, "findings": legacy}}
                findings = learner.tick([close, receipt, wait, {**capacity, "ts": 3590}], now=3600)
                self.assertFalse(any(f["query"] == "top_lever" for f in findings))

    def test_live_liveness_orders_departures_and_reopening_by_source(self):
        subject = {"repo": "owner/repo", "ticket": 1}
        ready = {**subject, "event": "enqueued", "kind": "build", "ts": 1600, "data": {}, "row_id": "journal:8"}
        opened = learner.tick([ready], now=1800)
        legacy = {
            "version": learner.VERSION, "query": "wait", "evidence": ["journal:7"], "lever": None,
            "frees": ["owner/repo#1"], "checked": None, "predicted": {"reasons": [{"reason": "closed_issue"}]},
        }
        for event, closed_at, expected_late in (
            ("refused", 1500, ["owner/repo#1"]),
            ("refused", 1700, []),
            ("ticket_closed", 1700, []),
            ("ticket_abandoned", 1700, []),
            ("ticket_closed", 1850, []),
        ):
            with self.subTest(event=event, ts=closed_at):
                closed = {**subject, "event": event, "ts": closed_at, "row_id": "journal:7",
                          "data": {"reason": "issue is closed"}}
                stale = [legacy] if event == "refused" else []
                receipts = [{"event": "learner_tick", "ts": at + 100,
                             "data": {"boundary": at, "findings": saved}}
                            for at, saved in ((1800, stale + opened), (3600, stale))]
                findings = learner.tick([ready, closed, *receipts], now=5500)
                late = next((f["frees"] for f in findings if f["query"] == "liveness"), [])
                self.assertEqual(late, expected_late)
