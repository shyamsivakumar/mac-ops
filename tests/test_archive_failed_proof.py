import argparse
import contextlib
import importlib.machinery
import importlib.util
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
REPO = "shyamsivakumar/mac-ops"
HEAD = "a" * 40


def item(number, request=None, **fields):
    return {"id": number, "args": {"clientRequestId": request, "message": "fixture"}, **fields}


def route(kind, number):
    return f"repos/{REPO}/{kind}/{number}"


class ArchiveFailedProof(unittest.TestCase):
    def setUp(self):
        path = ROOT / "coordinator" / "bin" / "coordq"
        loader = importlib.machinery.SourceFileLoader("coordq_archive_failed_proof", str(path))
        self.q = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
        loader.exec_module(self.q)
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.q.DIR = scratch.name
        self.queue = self.root / "queue.json"
        self.archive = self.root / "failed-archive.jsonl"
        self.marker = self.root / "archive-failed.last"
        self.config = self.root / "tickets.json"
        self.config.write_text(json.dumps({"repos": {REPO: {"key": "MO"}}}))
        self.q.TICKETS_CONFIG = str(self.config)
        self.replies = {}
        reader = patch.object(self.q, "gh_json", side_effect=self.lookup)
        self.lookup_mock = reader.start()
        self.addCleanup(reader.stop)

    def lookup(self, endpoint):
        reply = self.replies[endpoint]
        if isinstance(reply, Exception):
            raise reply
        return reply

    def seed(self, *failed):
        self.queue.write_text(json.dumps({"next": 100, "items": [{"id": 90}], "failed": failed}))

    def archived(self):
        return [json.loads(line) for line in self.archive.read_text().splitlines()]

    def archive_cli(self, *flags):
        stdout = io.StringIO()
        with patch.object(sys, "argv", ["coordq", "archive-failed", *flags]), contextlib.redirect_stdout(stdout):
            self.q.main()
        return stdout.getvalue()

    def test_dry_run_and_mixed_refs_archive_every_field_once(self):
        merged = item(1, f"gate:{REPO}#20:{HEAD}", pre=[{"args": {"nested": [1, "value"]}}])
        duplicate_ref = item(2, f"fix:{REPO}#20:rebase-{HEAD[:8]}")
        open_issue = item(3, f"ticket:{REPO}#21:a2")
        closed_issue = item(4, actionKey=f"ticket:{REPO}#22:a1")
        closed_pr = item(5, claim=[REPO, 23, [], "fixture", HEAD, "main", HEAD])
        self.seed(merged, duplicate_ref, open_issue, closed_issue, closed_pr)
        old = b'{"id":101,"why":"history","archivedAt":1}\n'
        self.archive.write_bytes(old)
        self.replies = {
            route("pulls", 20): [{"number": 20, "state": "closed", "merged": True}],
            route("issues", 21): [{"number": 21, "state": "open"}],
            route("issues", 22): [{"number": 22, "state": "closed"}],
            route("pulls", 23): [{"number": 23, "state": "closed", "merged": False}],
        }
        snapshot = {f.name: f.read_bytes() for f in self.root.iterdir()}
        preview = self.archive_cli("--dry-run")
        self.assertIn("#1", preview)
        self.assertNotIn("#3 ", preview)
        self.assertIn("would archive 4 failed items", preview)
        self.assertEqual({f.name: f.read_bytes() for f in self.root.iterdir()}, snapshot)
        self.assertCountEqual([c.args[0] for c in self.lookup_mock.call_args_list], self.replies)
        self.lookup_mock.reset_mock()

        self.assertIn("archived 4 failed items", self.archive_cli())
        self.assertCountEqual([c.args[0] for c in self.lookup_mock.call_args_list], self.replies)
        self.assertTrue(self.archive.read_bytes().startswith(old))
        rows = self.archived()[1:]
        self.assertEqual(len(rows), 4)
        expected = [(merged, "merged"), (duplicate_ref, "merged"), (closed_issue, "closed"), (closed_pr, "closed")]
        for idx, (original, reason) in enumerate(expected):
            row = rows[idx]
            self.assertGreater(row.pop("archivedAt"), 0)
            self.assertTrue(row.pop("why").endswith(reason))
            self.assertEqual(row, original)
        self.assertEqual(json.loads(self.queue.read_text()), {"next": 100, "items": [{"id": 90}], "failed": [open_issue]})
        after = self.archive.read_bytes()
        self.assertIn("archived 0 failed items", self.archive_cli())
        self.assertEqual(self.archive.read_bytes(), after)

    def test_timeout_read_error_bad_reply_and_unidentified_work_stay(self):
        remaining = [item(i, f"ticket:{REPO}#{i}:a1") for i in range(1, 5)]
        remaining += [item(6, "ticket:bad/../project#30:a1"),
                      item(7, f"ticket:{REPO}#7:a1", actionKey=f"fix:{REPO}#4:{HEAD}"),
                      item(8, f"check:{REPO}#8:{HEAD}"), item(9), {"id": [], "args": {}}, None]
        self.seed(*remaining, item(5, f"ticket:{REPO}#5:a1"))
        self.replies = {
            route("issues", 1): subprocess.TimeoutExpired("gh", 40),
            route("issues", 2): self.q.GhReadError(route("issues", 2), "denied"),
            route("issues", 3): [{"number": 300, "state": "closed"}],
            route("issues", 4): [{"number": 4, "state": "closed", "pull_request": {}}],
            route("issues", 5): [{"number": 5, "state": "closed"}],
            route("pulls", 8): [{"number": 8, "state": "closed", "merged": "yes"}],
        }
        with contextlib.redirect_stderr(io.StringIO()) as stderr:
            self.assertIn("archived 1 failed item", self.archive_cli())
        self.assertIn("could not read 5 work states", stderr.getvalue())
        self.assertCountEqual([c.args[0] for c in self.lookup_mock.call_args_list], self.replies)
        self.assertEqual([r["id"] for r in self.archived()], [5])
        self.assertEqual(json.loads(self.queue.read_text())["failed"], remaining)

    def test_append_and_queue_save_failures_keep_records_and_retry_once(self):
        failed = item(1, f"ticket:{REPO}#10:a1")
        self.seed(failed)
        self.replies[route("issues", 10)] = [{"number": 10, "state": "closed"}]
        before = self.queue.read_bytes()
        stderr = io.StringIO()
        self.archive.mkdir()
        with contextlib.redirect_stderr(stderr), self.assertRaises(SystemExit):
            self.archive_cli()
        self.assertEqual(self.queue.read_bytes(), before)
        self.archive.rmdir()

        partial = b'{"id":1,"args":'
        self.archive.write_bytes(partial)
        with patch.object(self.q, "save", side_effect=OSError("fixture queue save error")), \
                contextlib.redirect_stderr(stderr), self.assertRaises(SystemExit):
            self.archive_cli()
        self.assertIn("fixture queue save error", stderr.getvalue())
        self.assertEqual(self.queue.read_bytes(), before)
        appended = self.archive.read_bytes()
        self.assertTrue(appended.startswith(partial + b"\n"))
        self.assertEqual(json.loads(appended.splitlines()[1])["args"], failed["args"])
        self.assertIn("archived 1 failed items", self.archive_cli())
        self.assertEqual(self.archive.read_bytes(), appended)
        self.assertEqual(json.loads(self.queue.read_text())["failed"], [])

    def test_dispatch_runs_daily_and_preserves_a_change_during_the_lookup(self):
        self.seed(item(1, f"ticket:{REPO}#10:a1"))
        now = 1796342399
        another = item(2, f"ticket:{REPO}#11:a1")

        def lookup(endpoint):
            if endpoint == route("issues", 10):
                with self.q.Lock(False) as lock:
                    self.assertIsNotNone(lock)
                    queue = self.q.load()
                    queue["failed"].append(another)
                    self.q.save(queue)
                return [{"number": 10, "state": "closed"}]
            self.assertEqual(endpoint, route("issues", 11))
            return [{"number": 11, "state": "closed"}]

        self.lookup_mock.side_effect = lookup
        with patch.multiple(self.q, drain=lambda: None, flush_provider_blocks=lambda: None,
                            safe_refill=lambda _: None, probe_one_block=lambda: None), \
                patch.object(self.q.time, "time", return_value=now) as clock, \
                contextlib.redirect_stdout(io.StringIO()):
            self.q.cmd_dispatch(argparse.Namespace(dry_run=True))
            self.q.cmd_dispatch(argparse.Namespace(dry_run=False, drain_only=True))
            self.lookup_mock.assert_not_called()
            self.assertFalse(self.marker.exists())
            self.q.cmd_dispatch(argparse.Namespace(dry_run=False))
            self.q.cmd_dispatch(argparse.Namespace(dry_run=False))
            self.assertEqual(json.loads(self.queue.read_text())["failed"], [another])
            self.assertEqual(self.lookup_mock.call_count, 1)
            clock.return_value = now + 1
            self.q.cmd_dispatch(argparse.Namespace(dry_run=False))
        self.assertEqual([r["id"] for r in self.archived()], [1, 2])
        self.assertEqual(json.loads(self.queue.read_text())["failed"], [])

    def test_ascend_repo_names_and_configured_flags_skip_all_reads(self):
        flagged = "shyamsivakumar/marked-repo"
        self.config.write_text(json.dumps({"repos": {flagged.upper(): {"ascend": True}}}))
        excluded = [item(1, "ticket:shyamsivakumar/ascend-mcp#10:a1"),
                    item(2, f"gate:{flagged}#11:{HEAD}")]
        self.seed(*excluded)
        self.replies = {
            "repos/shyamsivakumar/ascend-mcp/issues/10": [{"number": 10, "state": "closed"}],
            f"repos/{flagged}/pulls/11": [{"number": 11, "state": "closed", "merged": True}],
        }
        self.assertIn("archived 0 failed items", self.archive_cli())
        self.lookup_mock.assert_not_called()
        self.assertEqual(json.loads(self.queue.read_text())["failed"], excluded)
        self.assertFalse(self.archive.exists())

    def test_board_supervisor_and_continuation_refs_use_correct_endpoints(self):
        thread = "5c860243-0317-4476-9aa9-36106d30d3c1"
        open_pr = item(8, actionKey=f"regate:{REPO}#28:{HEAD}")
        self.seed(item(1, actionKey=f"finish:{REPO}#21:{HEAD}"),
                  item(2, actionKey=f"link:{REPO}#22:{HEAD}"),
                  item(3, actionKey=f"supervisor:ticket:{REPO}#23:a1"),
                  item(4, f"continue:{REPO}#24:{thread}"),
                  item(5, f"continue:{REPO}#25:{HEAD}:resend"),
                  item(6, tool="t3_thread_send", messageTitle="MO#26 continue", args={"threadId": thread}),
                  item(7, actionKey=f"supervisor:scope_to_builder:gate:{REPO}#27:{HEAD}"),
                  open_pr)
        self.replies = {route("pulls", n): [{"number": n, "state": "closed", "merged": True}]
                        for n in (21, 22, 25, 27)}
        self.replies.update({route("issues", n): [{"number": n, "state": "closed"}] for n in (23, 24, 26)})
        self.replies[route("pulls", 28)] = [{"number": 28, "state": "open", "merged": False}]
        self.replies[route("pulls", 24)] = [{"number": 24, "state": "open", "merged": False}]
        self.assertIn("archived 7 failed items", self.archive_cli())
        self.assertEqual([r["id"] for r in self.archived()], list(range(1, 8)))
        self.assertEqual(json.loads(self.queue.read_text())["failed"], [open_pr])
        self.assertCountEqual([c.args[0] for c in self.lookup_mock.call_args_list],
                              set(self.replies) - {route("pulls", 24)})

    def test_unreadable_repo_policy_leaves_queue_intact(self):
        self.seed(item(1, f"ticket:{REPO}#10:a1"))
        self.replies[route("issues", 10)] = [{"number": 10, "state": "closed"}]
        self.config.write_text('{"repos": []}')
        before = self.queue.read_bytes()
        with contextlib.redirect_stderr(io.StringIO()) as stderr, self.assertRaises(SystemExit):
            self.archive_cli()
        self.assertIn("no readable repos mapping", stderr.getvalue())
        self.lookup_mock.assert_not_called()
        self.assertEqual(self.queue.read_bytes(), before)
        self.assertFalse(self.archive.exists())

    def test_bad_queue_dry_run_has_no_side_effects(self):
        self.queue.write_bytes(b'{"failed":[')
        with contextlib.redirect_stderr(io.StringIO()) as stderr, self.assertRaises(SystemExit):
            self.archive_cli("--dry-run")
        self.assertIn("archive-failed", stderr.getvalue())
        self.assertEqual(len(stderr.getvalue().splitlines()), 1)
        self.assertCountEqual(self.root.iterdir(), [self.queue, self.config])
        self.lookup_mock.assert_not_called()
