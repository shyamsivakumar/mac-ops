import json
import os
from contextlib import nullcontext
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from tests.test_supervisor_events_proof import load_supervisor


REPO = "shyamsivakumar/mac-ops"


class WaitGraphProof(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.qpath = root / "queue.json"
        self.qpath.write_text('{"items": []}')
        self.config = root / "tickets.json"
        self.settings = {"repos": {REPO: {"key": "MO"}}, "template": ["Blocked by", "Scope and non-goals"]}
        self.config.write_text(json.dumps(self.settings))
        self.now = datetime(2026, 12, 3, 19, tzinfo=timezone.utc).timestamp()
        self.sup = load_supervisor()
        self.graph = self.sup.wait_graph
        self.board, self.journal = self.sup.claim_board, self.sup.journal
        self.logs, self.pulls, self.issues = [], [], []
        self.q = SimpleNamespace(TICKETS_CONFIG=str(self.config), merge_mode=lambda *_: "lane",
                                 gh_json=self.github, read_receipts=lambda: None, log=self.logs.append,
                                 Lock=lambda *_: nullcontext(True), path=lambda _: self.qpath,
                                 cmd_dispatch=lambda _, supervise: supervise(),
                                 t3_call=None, thread_status_or_none=None)
        for fixture in (
            patch.dict(os.environ, {"COORD_JOURNAL_DIR": str(root), "COORD_INBOX_HOOK": "off"}),
            patch.object(self.journal.time, "time", side_effect=lambda: self.now),
            patch.object(self.journal, "installation_receipt", return_value={}),
        ):
            fixture.start()
            self.addCleanup(fixture.stop)

    def github(self, endpoint, **kwargs):
        self.assertTrue(kwargs["fresh"])
        return self.pulls if "/pulls?" in endpoint else [*self.issues, *({**pr, "pull_request": {}} for pr in self.pulls)]

    def claim(self, number, files):
        self.now += 1
        return self.board.claim(f"{REPO}#{number}", files, f"ticket:{REPO}#{number}:a1", 120, None)

    @staticmethod
    def issue(number, path="", blocked="None"):
        return {
            "state": "open", "number": number, "title": f"MO-{number} · Ticket {number}",
            "labels": [{"name": "stage:todo"}], "updated_at": "2026-12-03T18:59:00Z",
            "body": f"## Scope and non-goals\nIn:\n- `{path}`\n\n## Blocked by\n{blocked}\n",
        }

    @staticmethod
    def pull(number, issue, head, base):
        return {"number": number, "title": f"Refs #{issue}", "body": None, "state": "open",
                "head": {"ref": head, "repo": {"full_name": REPO}}, "base": {"ref": base}}

    def cycle(self):
        first = self.claim(2, ["src/second.py"])
        self.claim(1, ["src/shared.py::write,flush"])
        self.claim(4, ["src/outside.py"])
        self.issues = [self.issue(1), self.issue(2, blocked="- `MO-3`\n- #4"),
                       self.issue(3, "src/shared.py::flush"), self.issue(4)]
        self.pulls = [self.pull(20, 1, "child", "base"), self.pull(30, 2, "base", "main")]
        return first

    def tick(self):
        self.now += 1
        with patch.object(self.sup, "_recover", return_value=None):
            return self.sup.dispatch(self.q)

    def events(self, name):
        path = Path(self.journal.journal_path(self.now))
        return [r for line in path.read_text().splitlines() if (r := json.loads(line))["event"] == name]

    def held(self):
        return {r["ticket"] for r in self.board.live()}

    def test_three_ticket_cycle_releases_youngest_acquisition(self):
        first = self.cycle()
        self.now += 1
        self.board.handover(first["data"]["claim_id"], first["data"]["owner"])
        self.tick()
        self.tick()
        self.assertEqual(self.held(), {2, 4})
        broken, = self.events("wait_cycle_broken")
        self.assertEqual(broken["ticket"], 1)
        self.assertEqual(broken["data"]["cycle"], [[REPO, 1], [REPO, 2], [REPO, 3]])
        release, = [r for r in self.board.audit() if r["data"]["action"] == "release"]
        self.assertEqual(release["data"]["claim_id"], broken["data"]["claim_id"])
        self.assertEqual(broken["data"]["graph_version"], 1)

    def test_acyclic_disjoint_function_and_rollback(self):
        self.cycle()
        self.issues[2] = self.issue(3, "src/shared.py::read")
        self.tick()
        self.assertEqual(self.held(), {1, 2, 4})
        self.issues[2] = self.issue(3, "src/shared.py")
        self.config.write_text(json.dumps({**self.settings, "waitGraph": "off"}))
        with patch.object(self.q, "gh_json") as github:
            self.tick()
        github.assert_not_called()
        self.assertEqual(self.events("wait_cycle_broken"), [])
        self.assertEqual(self.held(), {1, 2, 4})

    def test_coupled_deferral_and_prepared_stack(self):
        self.cycle()
        self.issues[2] = self.issue(3, "src/disjoint.py")
        self.pulls.pop(0)
        self.journal.emit("stack_prepared", "ticket", repo=REPO, ticket=1, attempt=1, stackedOn="30:" + "a" * 40)
        self.journal.emit("start_deferred", "ticket", repo=REPO, ticket=3,
                          overlaps=[{"ref": 1, "path": "coupled cell Gate x Dispatch"}])
        self.tick()
        self.assertEqual(self.held(), {2, 4})

    def test_current_base_and_deferral_required(self):
        self.cycle()
        self.issues[2] = self.issue(3, "src/disjoint.py")
        self.journal.emit("start_deferred", "ticket", repo=REPO, ticket=3,
                          overlaps=[{"ref": 1, "path": "coupled cell Gate x Dispatch"}])
        self.now += 1
        self.journal.emit("ticket_started", "ticket", repo=REPO, ticket=3)
        self.tick()
        self.assertEqual(self.held(), {1, 2, 4})
        self.issues[2] = self.issue(3, "src/shared.py")
        self.pulls[0]["base"]["ref"] = "main"
        self.tick()
        self.assertEqual(self.held(), {1, 2, 4})

    def test_unreadable_stack_omits_its_edges(self):
        self.cycle()

        def missing(endpoint, **kwargs):
            if "/pulls?" in endpoint:
                raise OSError("offline")
            return self.github(endpoint, **kwargs)

        with patch.object(self.q, "gh_json", side_effect=missing):
            self.tick()
            self.assertEqual(self.held(), {1, 2, 4})
            self.issues[0] = self.issue(1, blocked="#2")
            self.tick()
        self.assertEqual(self.held(), {2, 4})
        self.assertEqual([r["data"]["source"] for r in self.events("wait_source_unreadable")], ["pulls", "pulls"])

    def test_malformed_claim_source_leaves_all_claims_intact(self):
        row = self.cycle()
        self.journal.emit("claim", "claims", repo=REPO, ticket=1,
                          data={**row["data"], "files": 123})
        with patch.object(self.board, "release", wraps=self.board.release) as release:
            self.tick()
        release.assert_not_called()
        failure, = self.events("wait_source_unreadable")
        self.assertEqual(failure["data"]["source"], "claims")

    def test_change_during_source_read_preserves_other_claim(self):
        first = self.cycle()

        def changed(endpoint, **kwargs):
            if "/issues?" in endpoint:
                self.board.release(first["data"]["claim_id"], reason="finished")
            return self.github(endpoint, **kwargs)

        with patch.object(self.q, "gh_json", side_effect=changed):
            self.tick()
        self.assertEqual(self.held(), {1, 4})
        self.assertEqual(self.events("wait_cycle_broken"), [])

    def test_cycles_are_distinct_from_downstream_and_isolated_nodes(self):
        graph = self.graph.build([(1, 2)], [(2, 3), (9, 9)], [(3, 1), (2, 4)], [(4, 5), (5, 6), (6, 5)])
        self.assertEqual(list(self.graph.cycles(graph)), [(1, 2, 3), (5, 6), (9,)])

    def test_release_youngest_of_two_claims_on_cycle_edges(self):
        older = self.claim(1, ["src/one.py"])
        self.claim(2, ["src/two.py"])
        self.board.handover(older["data"]["claim_id"], older["data"]["owner"])
        self.issues = [self.issue(1, blocked="#3"), self.issue(2, blocked="#4"),
                       self.issue(3, "src/two.py"), self.issue(4, "src/one.py")]
        self.tick()
        self.tick()
        self.assertEqual(self.held(), {1})
        broken, = self.events("wait_cycle_broken")
        self.assertEqual(broken["ticket"], 2)

    def test_issue_with_open_pr_is_not_waiting_for_a_start_claim(self):
        self.cycle()
        self.pulls.append(self.pull(40, 3, "already-built", "main"))
        self.tick()
        self.assertEqual(self.held(), {1, 2, 4})
        self.assertEqual(self.events("wait_cycle_broken"), [])

    def test_intersecting_cycles_include_every_cycle_edge(self):
        graph = self.graph.build([(1, 2)], [(2, 1)], [(2, 3), (2, 4)], [(3, 2)])
        self.assertEqual(list(self.graph.cycles(graph)), [(1, 2, 3)])

    def test_release_rechecks_all_cycle_claims_under_board_lock(self):
        first = self.cycle()
        release = self.board.release

        def changed(claim_id, **kwargs):
            release(first["data"]["claim_id"], reason="finished")
            return release(claim_id, **kwargs)

        with patch.object(self.board, "release", side_effect=changed):
            self.tick()
        self.assertEqual(self.held(), {1, 4})
        self.assertEqual(self.events("wait_cycle_broken"), [])
        self.assertEqual(self.events("wait_source_unreadable")[0]["data"]["source"], "release")

    def test_pull_outage_does_not_make_pr_owner_a_start_waiter(self):
        self.cycle()
        self.issues[0] = self.issue(1, blocked="#2")
        self.pulls.append(self.pull(40, 3, "already-built", "main"))

        def missing(endpoint, **kwargs):
            if "/pulls?" in endpoint:
                raise OSError("offline")
            return self.github(endpoint, **kwargs)

        with patch.object(self.q, "gh_json", side_effect=missing):
            self.tick()
        self.assertEqual(self.held(), {1, 2, 4})
        self.assertEqual(self.events("wait_cycle_broken"), [])

    def test_glob_waits_use_the_claim_board_scope(self):
        self.cycle()
        self.issues[2] = self.issue(3, "src/*.py")
        self.tick()
        self.assertEqual(self.held(), {2, 4})

    def test_malformed_repo_config_preserves_other_supervisor_work(self):
        self.cycle()
        self.config.write_text(json.dumps({**self.settings, "repos": {REPO: None}}))
        self.qpath.write_text(json.dumps({"items": [], "gatedHeads": {f"gate:{REPO}#99:" + "a" * 40: 7}}))
        self.journal.emit("gate_queued", "test", repo=REPO, pr=99, head="a" * 40)
        with patch.object(self.sup, "_recover", return_value="regate") as recover:
            self.sup.dispatch(self.q)
        self.assertEqual(recover.call_args.args[2], "regate")
        self.assertEqual(self.held(), {1, 2, 4})
        self.assertEqual(self.events("wait_source_unreadable")[0]["data"]["source"], "repos")

    def test_released_attempt_is_not_resumed_on_following_tick(self):
        self.cycle()
        self.journal.emit("ticket_started", "test", repo=REPO, ticket=1, attempt=1)
        self.tick()
        self.pulls.pop(0)
        with patch.object(self.sup, "_recover") as recover:
            self.sup.dispatch(self.q)
        recover.assert_not_called()
        self.assertEqual(self.held(), {2, 4})
